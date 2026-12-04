import json
import os
import sqlite3
import zipfile
from datetime import date, datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

import plotly.graph_objects as go
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

EPOCH = date(1970, 1, 1).toordinal()
PUSHUP_APP, SQUAT_APP = 'app.foxyfitness.pushups', 'app.foxyfitness.squats'
OUTPUT_FILE = 'health.html'
DRIVE_FILES = 'https://www.googleapis.com/drive/v3/files'

ACCENT, NEUTRAL = '#1a8a96', '#8a97a0'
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


def daily_activity(db, table, column):
    (order,) = db.execute(
        'SELECT app_id_priority_order FROM health_data_category_priority_table WHERE health_data_category = 1').fetchone()
    priority = {int(app): rank for rank, app in enumerate(order.split(','))}
    best = {}
    for app, local_date, total in db.execute(
            f'SELECT app_info_id, local_date, SUM({column}) FROM {table} GROUP BY app_info_id, local_date'):
        if app in priority and (local_date not in best or priority[app] < best[local_date][0]):
            best[local_date] = (priority[app], total)
    return {to_date(d): total for d, (_, total) in best.items()}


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
    return f'{MONTHS[d.month - 1]} {d.day}.'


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
            f'<dl><div><dt>Összesen · {min(values).year}. {hu_date(min(values))} óta</dt><dd>{fmt(sum(values.values()) / scale)}{suffix}</dd></div>'
            f'<div><dt>Legjobb nap</dt><dd>{fmt(values[best] / scale, decimals)}{suffix} · {hu_date(best)}</dd></div></dl>'
            f'<p class="why">{why}</p></article>')


def render(db, exported):
    pushups = with_rest_days(daily_reps(db, PUSHUP_APP), exported)
    squats = with_rest_days(daily_reps(db, SQUAT_APP), exported)
    steps = complete_days(daily_activity(db, 'steps_record_table', 'count'), exported)
    distance = complete_days(daily_activity(db, 'distance_record_table', 'distance'), exported)
    active = complete_days(daily_activity(db, 'active_calories_burned_record_table', 'energy'), exported)
    total = complete_days(daily_activity(db, 'total_calories_burned_record_table', 'energy'), exported)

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
    cards = ''.join([
        card('Fekvőtámasz', pushups,
             'Mell, váll, tricepsz és az egész törzs dolgozik egyszerre. Egy 10 éves vizsgálatban a 40-nél több '
             'fekvőtámaszra képes férfiaknál 96%-kal kevesebb szív- és érrendszeri betegség fordult elő, mint a '
             '10 alatt teljesítőknél. <b>Minden ismétléssel erősebb a szíved is.</b>'),
        card('Guggolás', squats,
             'A test legnagyobb izmait, a combot és a farizmot építi: ezek védik a térdet és a csípőt, és rengeteg '
             'vércukrot égetnek el. Idős korban az erős láb dönti el, hogy könnyedén felállsz-e a székből. '
             '<b>Minden guggolás befektetés a jövőbeli önállóságodba.</b>'),
        card('Lépés', steps,
             'Egy 11 éves vizsgálatban napi 7000 lépés felett 50–70%-kal alacsonyabb halálozási kockázatot mértek. '
             'A séta csökkenti a vérnyomást, kitisztítja a fejet és javítja az alvást. '
             '<b>Ma is minden lépés számít.</b>'),
        card('Távolság', distance,
             'Heti 150 perc élénk séta már teljesíti a WHO mozgásajánlását, és csökkenti a szívbetegség, '
             'a cukorbetegség és a depresszió kockázatát. <b>Minden kilométer egészségben megtett út.</b>',
             'km', scale=1000, decimals=1),
    ])
    last = max(pushups | steps)
    return TEMPLATE.format(cards=cards, charts=charts, last=last)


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
.why {{ margin: 0; padding: 10px 12px; border-radius: 8px; background: var(--accent-soft); font-size: 0.88rem; }}
.why b {{ color: var(--accent); }}
.pill {{ padding: 2px 8px; border-radius: 999px; font: 500 0.78rem 'IBM Plex Mono', monospace; }}
.ok {{ color: var(--ok); background: var(--ok-soft); }}
.bad {{ color: var(--bad); background: var(--bad-soft); }}
.panel {{ padding: 8px; }}
</style></head>
<body><main>
<header class="sec-head"><div class="eyebrow">Health Connect · utolsó adat: {last}</div><h1>Biometrics</h1></header>
<section><p class="note">Nagy szám: utolsó 7 nap átlaga (kiemelt oszlopok, szaggatott vonal) · címke: változás az előző 7 naphoz képest · grafikon: utolsó 30 nap</p>
<div class="grid">{cards}</div></section>
{charts}
</main></body></html>
"""

if __name__ == '__main__':
    zip_bytes, exported = download_latest_export(os.environ['HC_EXPORT_FOLDER_ID'], os.environ['GDRIVE_SA_KEY'])
    with open(OUTPUT_FILE, 'w') as f:
        f.write(render(open_export(zip_bytes), exported))
