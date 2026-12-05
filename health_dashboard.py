import json
import os
import sqlite3
import subprocess
import zipfile
from calendar import monthrange
from datetime import date, datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

import plotly.graph_objects as go
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

EPOCH = date(1970, 1, 1).toordinal()
LOCAL_HOUR = '(start_time / 1000 + start_zone_offset) / 3600 % 24'
VIGOROUS = 1
WHO_WEIGHTED_MS = f'(end_time - start_time) * CASE type WHEN {VIGOROUS} THEN 2 ELSE 1 END'
PUSHUP_APP, SQUAT_APP = 'app.foxyfitness.pushups', 'app.foxyfitness.squats'
OUTPUT_FILE = 'health.html'
DRIVE_FILES = 'https://www.googleapis.com/drive/v3/files'
COMMIT_URL = 'https://github.com/ha5la/ha5la.github.io/commit/'

ACCENT, NEUTRAL = '#1a8a96', '#8a97a0'
MONTH_NAMES = 'Január Február Március Április Május Június Július Augusztus Szeptember Október November December'.split()
WEEKDAYS = 'H K Sze Cs P Szo V'.split()
MONTHS = 'jan. febr. márc. ápr. máj. jún. júl. aug. szept. okt. nov. dec.'.split()


def to_date(local_date):
    return date.fromordinal(EPOCH + local_date)


def daily_reps(db, app):
    rows = db.execute('''
        SELECT s.local_date, SUM(g.repetitions_count)
        FROM exercise_session_record_table s JOIN exercise_segments_table g ON g.parent_key = s.row_id
        JOIN application_info_table a ON a.row_id = s.app_info_id
        WHERE a.package_name = ?
        GROUP BY s.local_date''', (app,))
    return {to_date(d): reps for d, reps in rows}


def day_sources(db, table):
    (order,) = db.execute(
        'SELECT app_id_priority_order FROM health_data_category_priority_table WHERE health_data_category = 1').fetchone()
    priority = {int(app): rank for rank, app in enumerate(order.split(','))}
    best = {}
    for app, local_date in db.execute(f'SELECT DISTINCT app_info_id, local_date FROM {table}'):
        if app in priority and (local_date not in best or priority[app] < priority[best[local_date]]):
            best[local_date] = app
    return best


def daily_activity(db, table, column):
    sources = day_sources(db, table)
    return {to_date(d): total for app, d, total in db.execute(
        f'SELECT app_info_id, local_date, SUM({column}) FROM {table} GROUP BY app_info_id, local_date')
        if sources.get(d) == app}


def daily_active_minutes(db):
    rows = db.execute(f'''
        SELECT local_date, SUM({WHO_WEIGHTED_MS})
        FROM activity_intensity_record_table GROUP BY local_date''')
    return {to_date(d): round(ms / 60000) for d, ms in rows}


def hourly_reps(db, app):
    rows = db.execute(f'''
        SELECT s.local_date, {LOCAL_HOUR}, SUM(g.repetitions_count)
        FROM exercise_session_record_table s JOIN exercise_segments_table g ON g.parent_key = s.row_id
        JOIN application_info_table a ON a.row_id = s.app_info_id
        WHERE a.package_name = ?
        GROUP BY 1, 2''', (app,))
    return {(to_date(d), h): reps for d, h, reps in rows}


def hourly_activity(db, table, column):
    sources = day_sources(db, table)
    return {(to_date(d), h): total for app, d, h, total in db.execute(
        f'SELECT app_info_id, local_date, {LOCAL_HOUR}, SUM({column}) FROM {table} GROUP BY 1, 2, 3')
        if sources.get(d) == app}


def hourly_active_minutes(db):
    rows = db.execute(f'''
        SELECT local_date, {LOCAL_HOUR}, SUM({WHO_WEIGHTED_MS})
        FROM activity_intensity_record_table GROUP BY 1, 2''')
    return {(to_date(d), h): round(ms / 60000) for d, h, ms in rows}


def weekday_hour_means(hourly, end, days):
    weekdays = [(end - timedelta(i)).weekday() for i in range(days)]
    sums = [[0] * 24 for _ in range(7)]
    for (d, h), v in hourly.items():
        if 0 <= (end - d).days < days:
            sums[d.weekday()][h] += v
    return [[v / weekdays.count(wd) for v in row] for wd, row in enumerate(sums)]


def peak_block(means, width=4):
    by_hour = [sum(row[h] for row in means) for h in range(24)]
    start = max(range(25 - width), key=lambda h: sum(by_hour[h:h + width]))
    end = start + width
    while not by_hour[start]:
        start += 1
    while not by_hour[end - 1]:
        end -= 1
    return start, end, sum(by_hour[start:end]) / sum(by_hour)


def open_export(zip_bytes):
    with zipfile.ZipFile(BytesIO(zip_bytes)) as z:
        db_bytes = z.read('health_connect_export.db')
    db = sqlite3.connect(':memory:')
    db.deserialize(db_bytes)
    return db


def window_mean(values, end, days):
    window = [v for day, v in values.items() if 0 <= (end - day).days < days]
    return sum(window) / len(window)


def rolling_mean(values, days):
    return [window_mean(values, d, days) for d in sorted(values)]


def weekly_trend(values):
    end = max(values)
    avg = window_mean(values, end, 7)
    previous = {d: v for d, v in values.items() if 7 <= (end - d).days < 14}
    return avg, change(avg, window_mean(previous, end - timedelta(7), 7) if previous else 0)


def change(current, previous):
    return round((current / previous - 1) * 100) if previous else None


def weekly_totals(values, weeks):
    end, start = max(values), min(values)
    full_weeks = min(weeks, ((end - start).days + 1) // 7)
    return [sum(v for d, v in values.items() if 7 * k <= (end - d).days < 7 * (k + 1))
            for k in reversed(range(full_weeks))]


def cumulative(values):
    result, running = {}, 0
    for d in sorted(values):
        running += values[d]
        result[d] = running
    return result


def with_rest_days(values, export_day):
    first = min(values)
    return {first + timedelta(i): values.get(first + timedelta(i), 0) for i in range((export_day - first).days)}


def export_day(modified_time):
    return datetime.fromisoformat(modified_time).astimezone(ZoneInfo('Europe/Budapest')).date()


def complete_days(values, export_day):
    return {d: v for d, v in values.items() if d < export_day}


def download_latest_export(folder_id, key_json):
    creds = service_account.Credentials.from_service_account_info(
        json.loads(key_json), scopes=['https://www.googleapis.com/auth/drive.readonly'])
    session = AuthorizedSession(creds)
    resp = session.get(DRIVE_FILES, timeout=30, params={
        'q': f"'{folder_id}' in parents and trashed = false and name contains '.zip'",
        'orderBy': 'modifiedTime desc', 'pageSize': 1, 'fields': 'files(id,modifiedTime)'})
    resp.raise_for_status()
    (latest,) = resp.json()['files']
    resp = session.get(f"{DRIVE_FILES}/{latest['id']}", params={'alt': 'media'}, timeout=120)
    resp.raise_for_status()
    return resp.content, export_day(latest['modifiedTime'])


def figure(*traces, y2=None):
    fig = go.Figure(traces)
    grid = 'rgba(128,128,128,0.2)'
    fig.update_layout(
        template='none', paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
        font=dict(family='IBM Plex Sans', color=NEUTRAL), height=340, bargap=0.15,
        margin=dict(l=50, r=50, t=40, b=40), hovermode='x unified',
        legend=dict(orientation='h', y=1.12, x=0),
        xaxis=dict(gridcolor=grid), yaxis=dict(gridcolor=grid))
    if y2:
        fig.update_layout(yaxis2=dict(title=y2, overlaying='y', side='right', showgrid=False))
    return fig


def bars(values, name, color, scale=1):
    days = sorted(values)
    return go.Bar(x=days, y=[values[d] / scale for d in days], name=name, marker_color=color, opacity=0.75)


def line(values, name, color, scale=1, **kwargs):
    days = sorted(values)
    return go.Scatter(x=days, y=[values[d] / scale for d in days], name=name, mode='lines',
                      line=dict(color=color, width=2.5, shape='spline'), **kwargs)


def fmt(x, decimals=0):
    return f'{x:,.{decimals}f}'.replace(',', ' ').replace('.', ',')


def hu_date(d):
    return f'{d.year}. {MONTHS[d.month - 1]} {d.day}.'


def sparkline(values, days=30):
    end = max(values)
    top = max(v for d, v in values.items() if (end - d).days < days)
    bars = ''.join(
        f'<rect class="{"now" if (end - d).days < 7 else "old"}" x="{(days - 1 - (end - d).days) * 10 + 1}" '
        f'y="{40 - 38 * v / top:.1f}" width="8" height="{38 * v / top:.1f}"/>'
        for d, v in values.items() if (end - d).days < days)
    avg_y = 40 - 38 * window_mean(values, end, 7) / top
    return (f'<svg class="spark" viewBox="0 0 {days * 10} 40" preserveAspectRatio="none">{bars}'
            f'<line x1="{(days - 7) * 10}" x2="{days * 10}" y1="{avg_y:.1f}" y2="{avg_y:.1f}"/></svg>')


def trend_pill(change):
    if change is None:
        return ''
    return f'<span class="pill {"ok" if change >= 0 else "bad"}">{"▲" if change >= 0 else "▼"} {change:+d}%</span>'


def card(title, values, why, unit='', scale=1, decimals=0):
    avg, change = weekly_trend(values)
    best = max(values, key=values.get)
    suffix = f' {unit}' if unit else ''
    return (f'<article class="card"><h3>{title}</h3>'
            f'<div class="big"><b>{fmt(avg / scale, decimals)}</b> {unit}/nap {trend_pill(change)}</div>'
            f'{sparkline(values)}'
            f'<dl><div><dt>Összesen</dt><dd>{fmt(sum(values.values()) / scale)}{suffix}<small>{hu_date(min(values))} óta</small></dd></div>'
            f'<div><dt>Legjobb nap</dt><dd>{fmt(values[best] / scale, decimals)}{suffix} · {hu_date(best)}</dd></div></dl>'
            f'<p class="why">{why}</p></article>')


def month_stats(values, year, month):
    month_values = [v for d, v in values.items() if (d.year, d.month) == (year, month)]
    return sum(month_values), sum(month_values) / len(month_values)


def compact(x, decimals):
    if x >= 1000:
        return f'{fmt(x / 1000, 1 if x < 9950 else 0)}k'
    return fmt(x, decimals)


def month_grid(values, year, month, unit, scale, decimals):
    total, avg = month_stats(values, year, month)
    prev = (year, month - 1) if month > 1 else (year - 1, 12)
    prev_avg = month_stats(values, *prev)[1] if any((d.year, d.month) == prev for d in values) else 0
    top = max(values.values()) or 1
    suffix = f' {unit}' if unit else ''
    cells = '<span></span>' * date(year, month, 1).weekday()
    for day in range(1, monthrange(year, month)[1] + 1):
        d = date(year, month, day)
        if d not in values:
            cells += '<span class="d none"></span>'
            continue
        i = values[d] / top
        cells += (f'<span class="d{" hi" if i > 0.55 else ""}" style="--i:{i * 100:.0f}%" '
                  f'title="{hu_date(d)}: {fmt(values[d] / scale, decimals)}{suffix}">'
                  f'{compact(values[d] / scale, decimals)}</span>')
    return (f'<div class="month"><div class="mhead"><b>{MONTH_NAMES[month - 1]}</b>'
            f'{trend_pill(change(avg, prev_avg))}</div>'
            f'<div class="msum">{fmt(total / scale)}{suffix} · {fmt(avg / scale, decimals)}{suffix}/nap</div>'
            f'<div class="days">{"".join(f"<i>{w}</i>" for w in WEEKDAYS)}{cells}</div></div>')


def goal(minutes, target=150):
    end = max(minutes)
    now = sum(v for d, v in minutes.items() if (end - d).days < 7)
    weeks = weekly_totals(minutes, 12)
    status = '<span class="pill ok">✓ teljesítve</span>' if now >= target else \
        f'<span class="pill neutral">még {target - now} perc</span>'
    top = max(weeks + [now, target]) * 1.1
    starts = [end - timedelta(7 * (len(weeks) - i) - 1) for i in range(len(weeks))]
    columns = ''.join(f'<div class="{"ok" if w >= target else "old"}" '
                      f'style="height:{w / top * 100:.0f}%;--f:{min(target / max(w, 1), 1) * 100:.0f}%">'
                      f'<b class="v">{w}</b></div>' for w in weeks)
    labels = ''.join(f'<span class="l">{d.month}. {d.day}.</span>' for d in starts[:-1])
    return (f'<article class="card goal"><h3>WHO heti mozgáscél</h3>'
            f'<div class="big"><b>{now}</b> / {target} perc az utolsó 7 napban '
            f'{trend_pill(change(now, weeks[-2]) if len(weeks) >= 2 else None)} {status}</div>'
            f'<div class="meter"><span style="width:{min(now / target, 1) * 100:.0f}%"></span></div>'
            f'<div class="weeks" style="--t:{target / top * 100:.0f}%">{columns}</div>'
            f'<div class="wlabels">{labels}<span class="l">utolsó 7 nap</span></div>'
            '<p class="note">Egy oszlop = egy hét (7 nap) aktív perce, alatta a hét első napja; a jobb szélső a fenti '
            'szám · zöld: cél teljesítve, halványabb rész: ráadás a 150 perc fölött · szaggatott vonal: 150 perc · mérsékelt perc ×1, intenzív perc ×2</p>'
            '<p class="why">A WHO hetente legalább 150 perc mérsékelt vagy 75 perc intenzív mozgást ajánl. Egy 650 ezer '
            'fős vizsgálatban a heti 150 perc körüli mozgás átlagosan 3,4 évvel hosszabb élettel járt. <b>A cél heti '
            '150 perc, és innen minden perc ráadás.</b></p></article>')


def heatmap(rows, end, days=90):
    tabs, panels = '', ''
    for n, (title, noun, hourly) in enumerate(rows):
        means = weekday_hour_means(hourly, end, days)
        top = max(map(max, means))
        start = stop = 0
        if top:
            start, stop, share = peak_block(means)
            insight = f'{noun} {share * 100:.0f}%-a {start}–{stop} óra között volt.'
        else:
            insight = f'Az utolsó {days} napban nincs adat.'
        day = [sum(row[h] for row in means) / 7 for h in range(24)]
        cells = ''.join(f'<b>{w}</b>' for w in WEEKDAYS) + '<b class="avg">átlagos nap</b>'
        for h in range(24):
            cells += (f'<i>{h}</i>' if h % 3 == 0 else '<i></i>') + ''.join(
                f'<span style="--i:{means[wd][h] / top * 100 if top else 0:.0f}%" '
                f'title="{w} {h}–{h + 1} óra: átlag {compact(means[wd][h], 0)}"></span>' for wd, w in enumerate(WEEKDAYS))
            peak = ' class="peak"' if start <= h < stop else ''
            cells += (f'<em{peak} style="--w:{day[h] / max(day) * 100 if top else 0:.0f}%" '
                      f'title="{h}–{h + 1} óra: átlag naponta {compact(day[h], 0)}"></em>')
        tabs += f'<button class="tab" data-tab="{n}" aria-selected="{str(n == 0).lower()}">{title}</button>'
        panels += (f'<div class="hpanel" data-panel="{n}"{"" if n == 0 else " hidden"}><p class="insight">{insight}</p>'
                   f'<div class="hours"><b></b>{cells}</div></div>')
    return f'<div class="tabs">{tabs}</div>{panels}'


def calendar(activities):
    tabs, panels = '', ''
    for n, a in enumerate(activities):
        tabs += f'<button class="tab" data-tab="{n}" aria-selected="{str(n == 0).lower()}">{a["title"]}</button>'
        years = sorted({d.year for d in a['values']})
        pages = ''
        for y in years:
            months = sorted({d.month for d in a['values'] if d.year == y})
            grids = ''.join(month_grid(a['values'], y, m, a.get('unit', ''), a.get('scale', 1), a.get('decimals', 0))
                            for m in months)
            pages += (f'<div class="year"{"" if y == years[-1] else " hidden"}><div class="ynav">'
                      f'<button data-go="-1"{" disabled" if y == years[0] else ""}>‹</button><b>{y}</b>'
                      f'<button data-go="1"{" disabled" if y == years[-1] else ""}>›</button></div>'
                      f'<div class="months">{grids}</div></div>')
        panels += f'<div data-panel="{n}"{"" if n == 0 else " hidden"}>{pages}</div>'
    return f'<div class="tabs">{tabs}</div>{panels}'


def render(db, exported, commit):
    pushups = with_rest_days(daily_reps(db, PUSHUP_APP), exported)
    squats = with_rest_days(daily_reps(db, SQUAT_APP), exported)
    steps = complete_days(daily_activity(db, 'steps_record_table', 'count'), exported)
    distance = complete_days(daily_activity(db, 'distance_record_table', 'distance'), exported)
    active = complete_days(daily_activity(db, 'active_calories_burned_record_table', 'energy'), exported)
    total = complete_days(daily_activity(db, 'total_calories_burned_record_table', 'energy'), exported)
    active_minutes = with_rest_days(daily_active_minutes(db), exported)
    hours = heatmap([
        ('Fekvőtámasz', 'A fekvőtámaszaid', hourly_reps(db, PUSHUP_APP)),
        ('Guggolás', 'A guggolásaid', hourly_reps(db, SQUAT_APP)),
        ('Lépés', 'A lépéseid', hourly_activity(db, 'steps_record_table', 'count')),
        ('Aktív percek', 'Az aktív perceid', hourly_active_minutes(db)),
    ], exported - timedelta(1))

    steps_days = sorted(steps)

    figs = [
        ('Napi', 'Fekvőtámasz', figure(bars(pushups, 'napi', ACCENT),
                                       line(cumulative(pushups), 'összesen', NEUTRAL, yaxis='y2'), y2='összesen')),
        ('Napi', 'Guggolás', figure(bars(squats, 'napi', ACCENT),
                                    line(cumulative(squats), 'összesen', NEUTRAL, yaxis='y2'), y2='összesen')),
        ('Napi', 'Lépés', figure(bars(steps, 'napi', ACCENT),
                                 go.Scatter(x=steps_days, y=rolling_mean(steps, 7), name='7 napos átlag', mode='lines',
                                            line=dict(color=NEUTRAL, width=2.5, shape='spline')))),
        ('Km', 'Távolság', figure(bars(distance, 'napi km', ACCENT, scale=1000))),
        ('Kcal', 'Energia', figure(line(total, 'teljes', NEUTRAL, scale=1000),
                                   line(active, 'aktív', ACCENT, scale=1000, fill='tozeroy'))),
    ]
    charts = ''.join(f'<section><div class="sec-head"><div class="eyebrow">{unit}</div><h2>{title}</h2></div>'
                     f'<div class="panel">{f.to_html(full_html=False, include_plotlyjs="cdn" if i == 0 else False)}</div>'
                     '</section>'
                     for i, (unit, title, f) in enumerate(figs))
    activities = [
        dict(title='Fekvőtámasz', values=pushups, why=(
             'Mell, váll, tricepsz és az egész törzs dolgozik egyszerre. Egy 10 éves vizsgálatban a 40-nél több '
             'fekvőtámaszra képes férfiaknál 96%-kal kevesebb szív- és érrendszeri betegség fordult elő, mint a '
             '10 alatt teljesítőknél. <b>Minden ismétléssel erősebb a szíved is.</b>')),
        dict(title='Guggolás', values=squats, why=(
             'A test legnagyobb izmait, a combot és a farizmot építi: ezek védik a térdet és a csípőt, és rengeteg '
             'vércukrot égetnek el. Idős korban az erős láb dönti el, hogy könnyedén felállsz-e a székből. '
             '<b>Minden guggolás befektetés a jövőbeli önállóságodba.</b>')),
        dict(title='Lépés', values=steps, why=(
             'Egy 11 éves vizsgálat szerint, aki napi legalább 7000 lépést megtesz, annak jóval nagyobb az esélye '
             'a hosszú életre. '
             'A séta csökkenti a vérnyomást, kitisztítja a fejet és javítja az alvást. '
             '<b>Ma is minden lépés számít.</b>')),
        dict(title='Távolság', values=distance, why=(
             'Heti 150 perc élénk séta már teljesíti a WHO mozgásajánlását, és csökkenti a szívbetegség, '
             'a cukorbetegség és a depresszió kockázatát. <b>Minden kilométer egészségben megtett út.</b>'),
             unit='km', scale=1000, decimals=1),
    ]
    cards = ''.join(card(**a) for a in activities)
    last = max(pushups | steps)
    return TEMPLATE.format(hours=hours, goal=goal(active_minutes), commit=commit, commit_url=COMMIT_URL + commit, cards=cards, calendar=calendar(activities), charts=charts, last=last)


TEMPLATE = """<!DOCTYPE html>
<html lang="hu"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Biometrics</title>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wght@700;800&family=IBM+Plex+Sans:wght@400;500&family=IBM+Plex+Mono:wght@400&display=swap" rel="stylesheet">
<style>
:root {{ --bg: #f6f7f8; --surface: #fff; --fg: #172026; --muted: #56636c; --line: #d5dbdf; --accent: #0b6e79; --accent-soft: #dcefef;
  --ok: #1f7a4a; --ok-soft: #dff1e6; --bad: #b3261e; --bad-soft: #f9dfdc; color-scheme: light; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --bg: #0f1418; --surface: #161d22; --fg: #e3e9ec; --muted: #9aa8b1; --line: #2b363d; --accent: #4fc3cf; --accent-soft: #123338;
    --ok: #5fcf8f; --ok-soft: #14301f; --bad: #ff8a80; --bad-soft: #3d1a17; color-scheme: dark; }}
}}
body {{ margin: 0; background: var(--bg); color: var(--fg); font: 400 16px/1.55 'IBM Plex Sans', Arial, sans-serif; }}
h1, h2 {{ font-family: Archivo, Arial, sans-serif; margin: 0; letter-spacing: -0.01em; }}
h1 {{ font-size: clamp(2.1rem, 5vw, 3.3rem); font-weight: 800; line-height: 1.05; }}
h2 {{ font-size: clamp(1.45rem, 3vw, 1.9rem); font-weight: 700; }}
main {{ max-width: 1080px; margin: 0 auto; display: grid; gap: 56px; padding: 40px 16px 72px; }}
main > *, section > * {{ min-width: 0; }}
section {{ display: grid; gap: 16px; }}
.sec-head {{ display: grid; gap: 8px; }}
.eyebrow {{ font: 0.76rem 'IBM Plex Mono', monospace; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }}
.eyebrow a {{ color: inherit; text-transform: none; }}
.grid {{ display: grid; gap: 16px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 400px), 1fr)); }}
.card, .panel {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; }}
.card {{ display: grid; gap: 8px; padding: 16px 18px; }}
.card h3 {{ margin: 0; font: 0.76rem 'IBM Plex Mono', monospace; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }}
.big {{ display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; color: var(--muted); }}
.big b {{ font: 700 2rem/1.1 Archivo, Arial, sans-serif; font-variant-numeric: tabular-nums; color: var(--fg); }}
.note {{ margin: 0; font-size: 0.85rem; color: var(--muted); }}
.spark {{ width: 100%; height: 48px; }}
.spark .old {{ fill: var(--line); }}
.spark .now {{ fill: var(--accent); }}
.spark line {{ stroke: var(--fg); stroke-width: 2; stroke-dasharray: 4 3; vector-effect: non-scaling-stroke; }}
.card dl {{ display: flex; gap: 24px; margin: 0; padding-top: 8px; border-top: 1px solid var(--line); }}
.card dt {{ font-size: 0.8rem; color: var(--muted); }}
.card dd {{ margin: 0; font-weight: 500; font-variant-numeric: tabular-nums; }}
.card dd small {{ display: block; font-size: 0.72rem; font-weight: 400; color: var(--muted); opacity: 0.8; }}
.why {{ margin: 0; padding: 10px 12px; border-radius: 8px; background: var(--accent-soft); font-size: 0.88rem; }}
.why b {{ color: var(--accent); }}
.pill {{ padding: 2px 8px; border-radius: 999px; font: 500 0.78rem 'IBM Plex Mono', monospace; }}
.neutral {{ color: var(--accent); background: var(--accent-soft); }}
.meter {{ height: 10px; border-radius: 999px; background: var(--line); overflow: hidden; }}
.meter span {{ display: block; height: 100%; background: var(--ok); }}
.weeks, .wlabels {{ display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 6px; }}
.weeks {{ position: relative; height: 90px; margin-top: 18px; align-items: end; }}
.weeks::after {{ content: ""; position: absolute; z-index: 1; left: 0; right: 0; bottom: var(--t); border-top: 2px dashed var(--fg); }}
.weeks > div {{ position: relative; border-radius: 3px 3px 0 0; }}
.weeks .old {{ background: var(--line); }}
.weeks .ok {{ background: linear-gradient(to top, var(--ok) var(--f), color-mix(in srgb, var(--ok) 40%, var(--surface)) var(--f)); }}
.weeks .v {{ z-index: 2; position: absolute; bottom: 100%; left: 50%; transform: translateX(-50%); padding: 0 3px; background: var(--surface); font: 500 0.72rem 'IBM Plex Mono', monospace; color: var(--fg); }}
.wlabels .l {{ font: 0.68rem 'IBM Plex Mono', monospace; color: var(--muted); text-align: center; white-space: nowrap; overflow: hidden; }}
.wlabels .l:last-child {{ color: var(--fg); font-weight: 500; white-space: normal; }}
@media (max-width: 600px) {{ .weeks > :nth-last-child(n+7), .wlabels > :nth-last-child(n+7) {{ display: none; }} }}
.ok {{ color: var(--ok); background: var(--ok-soft); }}
.bad {{ color: var(--bad); background: var(--bad-soft); }}
.panel {{ padding: 8px; }}
[hidden] {{ display: none !important; }}
.hpanel {{ display: grid; gap: 12px; }}
.insight {{ margin: 0; font: 700 1.15rem Archivo, Arial, sans-serif; }}
.hours {{ display: grid; grid-template-columns: 2em repeat(7, minmax(0, 1fr)) minmax(0, 3fr); gap: 2px; }}
.hours .avg {{ text-align: left; padding-left: 12px; }}
.hours em {{ height: 14px; margin-left: 12px; width: calc(var(--w) - 12px); min-width: 1px; border-radius: 0 3px 3px 0; background: var(--line); }}
.hours em.peak {{ background: var(--accent); }}
.hours i {{ font: normal 0.66rem/14px 'IBM Plex Mono', monospace; color: var(--muted); }}
.hours b {{ font: 500 0.72rem 'IBM Plex Mono', monospace; color: var(--muted); text-align: center; }}
.hours span {{ height: 14px; border-radius: 3px; background: color-mix(in srgb, var(--accent) var(--i), var(--bg)); }}
.tabs {{ display: flex; flex-wrap: wrap; gap: 8px; }}
.tab, .ynav button {{ padding: 8px 14px; border: 1px solid var(--line); border-radius: 999px; background: var(--surface); color: var(--fg); font: 500 0.92rem 'IBM Plex Sans', Arial, sans-serif; cursor: pointer; }}
.tab[aria-selected="true"] {{ background: var(--fg); color: var(--bg); border-color: var(--fg); }}
.ynav {{ display: flex; align-items: center; gap: 16px; margin-bottom: 12px; font: 700 1.3rem Archivo, Arial, sans-serif; }}
.ynav button:disabled {{ opacity: 0.3; cursor: default; }}
.months {{ display: grid; gap: 16px; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); }}
@media (max-width: 600px) {{ .months {{ grid-template-columns: none; grid-auto-flow: column; grid-auto-columns: 85%; overflow-x: auto; scroll-snap-type: x mandatory; }}
  .month {{ scroll-snap-align: center; }} }}
.month {{ padding: 12px; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; }}
.mhead {{ display: flex; justify-content: space-between; align-items: center; font-family: Archivo, Arial, sans-serif; }}
.msum {{ margin: 2px 0 8px; font-size: 0.82rem; color: var(--muted); font-variant-numeric: tabular-nums; }}
.days {{ display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 3px; }}
.days i {{ font: normal 0.68rem 'IBM Plex Mono', monospace; color: var(--muted); text-align: center; }}
.d {{ aspect-ratio: 1; display: grid; place-items: center; border-radius: 4px; font: 0.68rem 'IBM Plex Mono', monospace; overflow: hidden;
  background: color-mix(in srgb, var(--accent) var(--i), var(--bg)); }}
.d.hi {{ color: var(--surface); }}
.d.none {{ background: none; border: 1px dashed var(--line); }}
</style></head>
<body><main>
<header class="sec-head"><div class="eyebrow">Health Connect · utolsó adat: {last} · szkript: <a href="{commit_url}">{commit:.7}</a></div><h1>Biometrics</h1></header>
{goal}
<section><p class="note">Nagy szám: utolsó 7 nap átlaga (kiemelt oszlopok, szaggatott vonal) · címke: változás az előző 7 naphoz képest · grafikon: utolsó 30 nap</p>
<div class="grid">{cards}</div></section>
<section><div class="sec-head"><div class="eyebrow">Havonta</div><h2>Naptár</h2></div>
<p class="note">Minél sötétebb a nap, annál többet mozogtál · címke: napi átlag az előző hónaphoz képest · rámutatva a pontos érték</p>
{calendar}</section>
<section><div class="sec-head"><div class="eyebrow">Az utolsó 90 nap</div><h2>Napszakok</h2></div>
<p class="note">Egy cella = a hét adott napjának egy órája · minél sötétebb, annál többet mozogtál akkor átlagosan · rámutatva a pontos átlag</p>
{hours}</section>
{charts}
</main>
<script>
document.addEventListener('click', e => {{
  const t = e.target.closest('[data-tab], [data-go]');
  if (!t) return;
  if (t.dataset.tab) {{
    const section = t.closest('section');
    section.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-selected', b === t));
    section.querySelectorAll('[data-panel]').forEach(p => p.hidden = p.dataset.panel !== t.dataset.tab);
  }} else {{
    const year = t.closest('.year');
    const next = t.dataset.go < 0 ? year.previousElementSibling : year.nextElementSibling;
    year.hidden = true;
    next.hidden = false;
  }}
  showLatestMonths();
}});
const showLatestMonths = () => document.querySelectorAll('.months').forEach(m => m.scrollLeft = m.scrollWidth);
showLatestMonths();
</script>
</body></html>
"""

if __name__ == '__main__':
    zip_bytes, exported = download_latest_export(os.environ['HC_EXPORT_FOLDER_ID'], os.environ['GDRIVE_SA_KEY'])
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    with open(OUTPUT_FILE, 'w') as f:
        f.write(render(open_export(zip_bytes), exported, commit))
