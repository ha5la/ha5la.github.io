import io
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import date, timedelta

import health_dashboard as hd

PUSHUP = 64
MODERATE, VIGOROUS = 0, 1
DAY = date(2026, 11, 24).toordinal() - date(1970, 1, 1).toordinal()


SCHEMA = '''
        CREATE TABLE application_info_table (row_id INTEGER PRIMARY KEY, package_name TEXT UNIQUE);
        CREATE TABLE exercise_session_record_table (row_id INTEGER PRIMARY KEY, app_info_id INTEGER, local_date INTEGER,
                                                    start_time INTEGER DEFAULT 0, start_zone_offset INTEGER DEFAULT 0);
        CREATE TABLE exercise_segments_table (parent_key INTEGER, segment_type INTEGER, repetitions_count INTEGER);
        CREATE TABLE health_data_category_priority_table (health_data_category INTEGER, app_id_priority_order TEXT);
        CREATE TABLE steps_record_table (app_info_id INTEGER, local_date INTEGER, count INTEGER,
                                         start_time INTEGER DEFAULT 0, start_zone_offset INTEGER DEFAULT 0);
        CREATE TABLE distance_record_table (app_info_id INTEGER, local_date INTEGER, distance REAL);
        CREATE TABLE active_calories_burned_record_table (app_info_id INTEGER, local_date INTEGER, energy REAL);
        CREATE TABLE total_calories_burned_record_table (app_info_id INTEGER, local_date INTEGER, energy REAL);
        CREATE TABLE activity_intensity_record_table (local_date INTEGER, type INTEGER, start_time INTEGER, end_time INTEGER,
                                                      start_zone_offset INTEGER DEFAULT 0);
'''


def make_db():
    return make_db_at(':memory:')


def local_time(local_date, hour, offset_hours=1):
    return ((local_date * 24 + hour - offset_hours) * 3600 + 1800) * 1000, offset_hours * 3600


def add_session(db, local_date, *segments, app=hd.PUSHUP_APP, hour=0):
    db.execute('INSERT OR IGNORE INTO application_info_table (package_name) VALUES (?)', (app,))
    (app_id,) = db.execute('SELECT row_id FROM application_info_table WHERE package_name = ?', (app,)).fetchone()
    row_id = db.execute('INSERT INTO exercise_session_record_table '
                        '(app_info_id, local_date, start_time, start_zone_offset) VALUES (?, ?, ?, ?)',
                        (app_id, local_date, *local_time(local_date, hour))).lastrowid
    db.executemany('INSERT INTO exercise_segments_table VALUES (?, ?, ?)',
                   [(row_id, kind, reps) for kind, reps in segments])


class DailyRepsTest(unittest.TestCase):
    def test_should_sum_pushup_repetitions_per_local_day(self):
        db = make_db()
        add_session(db, DAY, (PUSHUP, 20), (PUSHUP, 30))
        add_session(db, DAY, (PUSHUP, 50))
        add_session(db, DAY + 1, (PUSHUP, 10))
        self.assertEqual(hd.daily_reps(db, hd.PUSHUP_APP), {date(2026, 11, 24): 100, date(2026, 11, 25): 10})

    def test_should_not_count_squat_app_sessions_logged_as_pushups(self):
        db = make_db()
        add_session(db, DAY, (PUSHUP, 50))
        add_session(db, DAY, (PUSHUP, 20), app=hd.SQUAT_APP)
        self.assertEqual(hd.daily_reps(db, hd.PUSHUP_APP), {date(2026, 11, 24): 50})


PHONE, FIT = 4, 6


def add_steps(db, app, local_date, count, hour=0):
    db.execute('INSERT INTO steps_record_table VALUES (?, ?, ?, ?, ?)',
               (app, local_date, count, *local_time(local_date, hour)))


class DailyActivityTest(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        self.db.execute("INSERT INTO health_data_category_priority_table VALUES (1, '1,4,6')")

    def test_should_take_each_day_from_highest_priority_source_only(self):
        add_steps(self.db, PHONE, DAY, 1000)
        add_steps(self.db, PHONE, DAY, 500)
        add_steps(self.db, FIT, DAY, 1400)
        add_steps(self.db, FIT, DAY + 1, 700)
        self.assertEqual(hd.daily_activity(self.db, 'steps_record_table', 'count'),
                         {date(2026, 11, 24): 1500, date(2026, 11, 25): 700})

    def test_should_ignore_sources_missing_from_priority_list(self):
        add_steps(self.db, PHONE, DAY, 1000)
        add_steps(self.db, 9, DAY + 1, 300)
        self.assertEqual(hd.daily_activity(self.db, 'steps_record_table', 'count'), {date(2026, 11, 24): 1000})


class OpenExportTest(unittest.TestCase):
    def test_should_open_database_inside_export_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = f'{tmp}/health_connect_export.db'
            db = make_db_at(db_path)
            add_session(db, DAY, (PUSHUP, 42))
            db.commit()
            db.close()
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as z:
                z.write(db_path, 'health_connect_export.db')
        self.assertEqual(hd.daily_reps(hd.open_export(buf.getvalue()), hd.PUSHUP_APP), {date(2026, 11, 24): 42})


class RollingMeanTest(unittest.TestCase):
    def test_should_average_last_seven_calendar_days_skipping_missing_ones(self):
        d = date(2026, 11, 1)
        values = {d: 100, date(2026, 11, 3): 200, date(2026, 11, 8): 600}
        self.assertEqual(hd.rolling_mean(values, 7), [100, 150, 400])


class ExportDayTest(unittest.TestCase):
    def test_should_use_budapest_date_of_drive_modified_time(self):
        self.assertEqual(hd.export_day('2026-11-24T23:30:00.000Z'), date(2026, 11, 25))

    def test_should_drop_export_day_and_later(self):
        values = {date(2026, 11, 23): 1, date(2026, 11, 24): 2, date(2026, 11, 25): 3}
        self.assertEqual(hd.complete_days(values, date(2026, 11, 24)), {date(2026, 11, 23): 1})


class RestDaysTest(unittest.TestCase):
    def test_should_count_missing_days_until_export_day_as_zero(self):
        values = {date(2026, 11, 1): 5, date(2026, 11, 3): 2}
        self.assertEqual(hd.with_rest_days(values, date(2026, 11, 5)), {
            date(2026, 11, 1): 5, date(2026, 11, 2): 0, date(2026, 11, 3): 2, date(2026, 11, 4): 0})


def add_intensity_minute(db, local_date, kind, hour=0):
    start, offset = local_time(local_date, hour)
    db.execute('INSERT INTO activity_intensity_record_table VALUES (?, ?, ?, ?, ?)',
               (local_date, kind, start, start + 60001, offset))


class ActiveMinutesTest(unittest.TestCase):
    def test_should_count_vigorous_minutes_double(self):
        db = make_db()
        add_intensity_minute(db, DAY, MODERATE)
        add_intensity_minute(db, DAY, MODERATE)
        add_intensity_minute(db, DAY, VIGOROUS)
        self.assertEqual(hd.daily_active_minutes(db), {date(2026, 11, 24): 4})


class WeeklyTotalsTest(unittest.TestCase):
    def test_should_sum_full_weeks_ending_on_last_day_oldest_first(self):
        values = {date(2026, 11, d): d for d in range(1, 16)}
        self.assertEqual(hd.weekly_totals(values, 12), [sum(range(2, 9)), sum(range(9, 16))])

    def test_should_keep_only_the_most_recent_weeks(self):
        values = {date(2026, 11, d): 10 for d in range(1, 22)}
        self.assertEqual(hd.weekly_totals(values, 2), [70, 70])


class HourlyTest(unittest.TestCase):
    def test_should_bucket_sessions_by_local_start_hour(self):
        db = make_db()
        add_session(db, DAY, (PUSHUP, 30), hour=21)
        add_session(db, DAY, (PUSHUP, 10), hour=21)
        add_session(db, DAY, (PUSHUP, 5), hour=7)
        self.assertEqual(hd.hourly_reps(db, hd.PUSHUP_APP), {(date(2026, 11, 24), 21): 40, (date(2026, 11, 24), 7): 5})

    def test_should_take_hourly_activity_from_the_days_priority_source_only(self):
        db = make_db()
        db.execute("INSERT INTO health_data_category_priority_table VALUES (1, '4,6')")
        add_steps(db, PHONE, DAY, 100, hour=8)
        add_steps(db, FIT, DAY, 999, hour=9)
        self.assertEqual(hd.hourly_activity(db, 'steps_record_table', 'count'), {(date(2026, 11, 24), 8): 100})

    def test_should_count_vigorous_minutes_double_per_hour(self):
        db = make_db()
        add_intensity_minute(db, DAY, MODERATE, hour=18)
        add_intensity_minute(db, DAY, VIGOROUS, hour=18)
        self.assertEqual(hd.hourly_active_minutes(db), {(date(2026, 11, 24), 18): 3})


class WeekdayHourTest(unittest.TestCase):
    def test_should_average_each_weekday_hour_over_the_window(self):
        tuesday = date(2026, 11, 24)
        means = hd.weekday_hour_means({(tuesday, 21): 14, (tuesday - timedelta(14), 21): 99}, tuesday, 14)
        self.assertEqual(means[1][21], 7)
        self.assertEqual(sum(map(sum, means)), 7)

    def test_should_find_the_busiest_four_hour_block(self):
        row = [0] * 24
        row[8], row[20], row[21], row[22], row[23] = 2, 1.5, 1.5, 1.5, 1.5
        self.assertEqual(hd.peak_block([row] + [[0] * 24] * 6), (20, 24, 0.75))


    def test_should_trim_empty_hours_from_the_block_edges(self):
        row = [0] * 24
        row[7] = 3
        self.assertEqual(hd.peak_block([row] + [[0] * 24] * 6), (7, 8, 1))


class HeatmapTest(unittest.TestCase):
    def test_should_put_weekdays_in_columns_and_hours_in_rows(self):
        tuesday = date(2026, 11, 24)
        html = hd.heatmap([('Lépés', 'A lépéseid', {(tuesday, 0): 7})], tuesday, 7)
        header = '<b></b>' + ''.join(f'<b>{w}</b>' for w in hd.WEEKDAYS) + '<b class="avg">átlagos nap</b>'
        self.assertIn(header + '<i>0</i><span style="--i:0%" title="H 0–1 óra: átlag 0"></span>'
                      '<span style="--i:100%" title="K 0–1 óra: átlag 7"></span>', html)

    def test_should_add_an_average_day_profile_highlighting_the_peak_hours(self):
        tuesday = date(2026, 11, 24)
        html = hd.heatmap([('Lépés', 'A lépéseid', {(tuesday, 0): 7})], tuesday, 7)
        self.assertIn('<span style="--i:0%" title="V 0–1 óra: átlag 0"></span>'
                      '<em class="peak" style="--w:100%" title="0–1 óra: átlag naponta 1"></em><i></i>', html)
        self.assertIn('<em style="--w:0%" title="1–2 óra: átlag naponta 0"></em>', html)


class GoalTest(unittest.TestCase):
    def test_should_label_each_week_column_with_its_total_and_start_day(self):
        html = hd.goal({date(2026, 11, d): 30 for d in range(1, 15)})
        self.assertIn('<span class="l">11. 1.</span><span class="l">utolsó 7 nap</span>', html)
        self.assertEqual(html.count('<b class="v">210</b>'), 2)
        self.assertIn('--f:71%', html)


class WeeklyTrendTest(unittest.TestCase):
    def test_should_compare_last_seven_day_average_with_previous_seven(self):
        values = {date(2026, 11, d): 10 for d in range(1, 8)} | {date(2026, 11, d): 12 for d in range(8, 15)}
        self.assertEqual(hd.weekly_trend(values), (12, 20))

    def test_should_have_no_change_after_a_week_of_rest(self):
        values = {date(2026, 11, d): 0 for d in range(1, 8)} | {date(2026, 11, d): 30 for d in range(8, 15)}
        self.assertEqual(hd.weekly_trend(values), (30, None))

    def test_should_have_no_change_without_previous_week(self):
        self.assertEqual(hd.weekly_trend({date(2026, 11, 1): 5}), (5, None))


class MonthStatsTest(unittest.TestCase):
    def test_should_total_and_average_month_over_its_days(self):
        values = {date(2026, 11, 1): 10, date(2026, 11, 2): 20, date(2026, 12, 1): 5}
        self.assertEqual(hd.month_stats(values, 2026, 11), (30, 15))


class RenderTest(unittest.TestCase):
    def test_should_show_squat_total(self):
        db = make_db()
        db.execute("INSERT INTO health_data_category_priority_table VALUES (1, '4')")
        add_steps(db, PHONE, DAY, 1000)
        db.execute('INSERT INTO distance_record_table VALUES (?, ?, ?)', (PHONE, DAY, 800))
        add_intensity_minute(db, DAY, VIGOROUS)
        add_session(db, DAY, (PUSHUP, 50))
        add_session(db, DAY, (PUSHUP, 20), app=hd.SQUAT_APP, hour=7)
        add_session(db, DAY + 1, (PUSHUP, 25), app=hd.SQUAT_APP, hour=7)
        html = hd.render(db, date(2026, 11, 27), 'c804582abcdef')
        self.assertIn('<h2>Guggolás</h2>', html)
        card = html[html.index('<h3>Guggolás</h3>'):]
        card = card[:card.index('</article>')]
        self.assertIn('<dt>Összesen</dt><dd>45<small>2026. nov. 24. óta</small></dd>', card)
        self.assertIn('<dt>Legjobb nap</dt><dd>25 · 2026. nov. 25.</dd>', card)
        self.assertIn('title="2026. nov. 25.: 25"', html)
        self.assertIn('<i>H</i><i>K</i><i>Sze</i><i>Cs</i><i>P</i><i>Szo</i><i>V</i>', html)
        self.assertIn('A guggolásaid 100%-a 7–8 óra között volt', html)
        self.assertIn('<b>2</b> / 150 perc', html)
        self.assertIn('<a href="https://github.com/ha5la/ha5la.github.io/commit/c804582abcdef">c804582</a>', html)


def make_db_at(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


if __name__ == '__main__':
    unittest.main()
