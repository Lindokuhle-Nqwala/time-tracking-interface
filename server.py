"""Time Tracking Interface - Flask application.

Run with:  python server.py
"""

import logging
import math
import re
import sys
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Flask, jsonify, request, send_from_directory

from config import Config
from lib import time_slot_manager as slots
from lib.database import Database
from lib.jira_api import JiraAPI, JiraError, load_mock_codes, load_mock_projects
from lib.tempo_api import TempoAPI, TempoError

logger = logging.getLogger('time_tracking')

# A project is an issue key (ICT-82); "other work" in a space is just the space key (ICT).
PROJECT_KEY = re.compile(r'^[A-Z][A-Z0-9_]{1,19}(-\d{1,9})?$')
ISSUE_KEY = re.compile(r'^[A-Z][A-Z0-9_]{1,19}-\d{1,9}$')
GROUPS = ('tasks', 'meetings', 'training')
MAX_NOTES = 500
MAX_PERIOD_DAYS = 31        # a week or a month at most
LOCAL_USER = {'accountId': 'local', 'displayName': 'Local user', 'email': ''}


class BadRequest(Exception):
    pass


def load_timezone(name):
    """The time zone for worklog times.

    Windows has no time zone database of its own; Python gets it from the
    tzdata package. South Africa has no daylight saving, so a fixed +02:00
    is exact for the default zone if that package is missing.
    """
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == 'Africa/Johannesburg':
            return timezone(timedelta(hours=2), 'SAST')
        raise ValueError(
            f"Time zone '{name}' could not be loaded. Run:  python -m pip install tzdata\n"
            "and check the TIMEZONE value in .env.")


def create_app(cfg):
    app = Flask(__name__, static_folder='public', static_url_path='')
    db = Database(cfg.DATABASE_PATH)
    db.init_schema()
    tz = load_timezone(cfg.TIMEZONE)

    jira = (JiraAPI(cfg.JIRA_INSTANCE_URL, cfg.JIRA_USERNAME, cfg.JIRA_API_TOKEN,
                    cfg.JIRA_CLOUD_ID, cfg.JIRA_GATEWAY_URL)
            if cfg.needs_jira else None)
    tempo = (TempoAPI(cfg.TEMPO_API_BASE_URL, cfg.TEMPO_API_TOKEN)
             if cfg.WORKLOG_TARGET == 'tempo' else None)
    day = (cfg.WORK_START, cfg.WORK_END, cfg.LUNCH_START, cfg.LUNCH_END)

    # -- helpers ------------------------------------------------------------

    def current_user():
        """(account dict, user_id). Falls back to the saved user if Jira is down."""
        if jira is None:
            account = LOCAL_USER
        else:
            try:
                account = dict(jira.myself(), email=cfg.JIRA_USERNAME)
            except JiraError as error:
                saved = find_saved_user()
                if saved is None:
                    raise
                logger.warning('Jira unreachable, using saved user: %s', error)
                return saved
        user_id = db.upsert_user(account['accountId'], account['displayName'],
                                 account.get('email', ''))
        return account, user_id

    def find_saved_user():
        with db.connect() as connection:
            row = connection.execute(
                'SELECT * FROM users WHERE email = ? AND account_id != ?',
                (cfg.JIRA_USERNAME, 'local')).fetchone()
        if row is None:
            return None
        return ({'accountId': row['account_id'], 'displayName': row['display_name'],
                 'email': row['email']}, row['user_id'])

    def parse_date(text):
        try:
            return datetime.strptime(text or '', '%Y-%m-%d').date()
        except ValueError:
            raise BadRequest('Date must be in the form YYYY-MM-DD.')

    def at(date, minute):
        """A timezone-aware datetime for a minute of the given day."""
        return datetime.combine(date, time(0), tzinfo=tz) + timedelta(minutes=minute)

    def list_projects():
        """(projects, source, warning)"""
        warning = None
        if not cfg.USE_MOCK_DATA:
            try:
                return jira.get_projects(), 'jira', None
            except JiraError as error:
                logger.warning('Falling back to data/projects.json: %s', error)
                warning = f'Showing the saved project list because Jira failed: {error}'
        return load_mock_projects(cfg.DATA_DIR), 'file', warning

    def list_codes(project_key):
        """(list of {code, name, depth}, source, warning)"""
        warning = None
        if not cfg.USE_MOCK_DATA:
            try:
                return jira.get_codes(project_key), 'jira', None
            except JiraError as error:
                logger.warning('Falling back to data/codes.json: %s', error)
                warning = f'Showing the saved code list because Jira failed: {error}'
        return load_mock_codes(cfg.DATA_DIR, project_key), 'file', warning

    def remember_codes(project_key, items):
        project = db.find_project(project_key)
        project_id = project['project_id'] if project else db.upsert_project(
            project_key, project_key)
        for item in items:
            group = item.get('group') if item.get('group') in GROUPS else 'tasks'
            db.upsert_code(project_id, item['code'], item['name'], group)
        return project_id

    def resolve_code(project_key, code):
        """The code_id for a code that really belongs to the project's list."""
        project = db.find_project(project_key)
        found = project and db.find_code(project['project_id'], code)
        if not found:
            codes, _, _ = list_codes(project_key)
            project_id = remember_codes(project_key, codes)
            found = db.find_code(project_id, code)
        if not found:
            raise BadRequest(f'{code} is not a code of project {project_key}.')
        return found['code_id']

    def remote_worklogs(account, date):
        """Worklogs already in Jira/Tempo for the day, as minutes of the day."""
        found = []
        if cfg.WORKLOG_TARGET == 'jira':
            for item in jira.get_my_worklogs(at(date, 0), at(date, 24 * 60)):
                started = datetime.strptime(
                    item['started'], '%Y-%m-%dT%H:%M:%S.%f%z').astimezone(tz)
                if started.date() != date:
                    continue
                found.append({**item, 'issue': item['issueKey'],
                              'start_minute': started.hour * 60 + started.minute})
        elif cfg.WORKLOG_TARGET == 'tempo':
            for item in tempo.get_worklogs(account['accountId'], date.isoformat()):
                hours, minutes = item['startTime'].split(':')[:2]
                found.append({**item, 'issue': item['issueId'],
                              'start_minute': int(hours) * 60 + int(minutes)})
        for item in found:
            length = math.ceil(item['timeSpentSeconds'] / 60)
            item['end_minute'] = min(item['start_minute'] + length, 24 * 60)
        return found

    def reconcile(user_id, date):
        """Bring saved entries in line with what Jira/Tempo has now.

        A block that was deleted there is removed here, and a block that was
        moved or resized there takes its new times. Nothing is changed if the
        service cannot be reached. Returns a warning text, or None.
        """
        for entry in db.get_entries_for_date(user_id, date.isoformat()):
            changed = False
            for segment in entry['segments']:
                if segment['sync_status'] != 'synced' or not segment['external_id']:
                    continue
                try:
                    if segment['target'] == 'jira' and jira is not None:
                        remote = jira.get_worklog(entry['code'], segment['external_id'])
                        if remote:
                            started = datetime.strptime(
                                remote['started'], '%Y-%m-%dT%H:%M:%S.%f%z').astimezone(tz)
                            remote_date = started.date()
                            start = started.hour * 60 + started.minute
                    elif segment['target'] == 'tempo' and tempo is not None:
                        remote = tempo.get_worklog(segment['external_id'])
                        if remote:
                            remote_date = parse_date(remote['startDate'])
                            hours, minutes = remote['startTime'].split(':')[:2]
                            start = int(hours) * 60 + int(minutes)
                    else:
                        continue
                except (JiraError, TempoError) as error:
                    return f'Could not check for changes made outside this page: {error}'

                if remote is None or remote_date != date:
                    db.delete_segment(segment['worklog_id'])
                    changed = True
                    continue
                end = min(start + math.ceil(remote['timeSpentSeconds'] / 60), 24 * 60)
                if (start, end) != (segment['start_minute'], segment['end_minute']):
                    db.update_segment_times(segment['worklog_id'], start, end)
                    changed = True
            if changed:
                db.refresh_entry(entry['entry_id'])
        return None

    def send_segments(entry, account, date):
        """Send every block of an entry that has not been sent yet."""
        waiting = [s for s in entry['segments']
                   if s['sync_status'] in ('pending', 'failed') and not s['external_id']]
        if not waiting:
            return

        target = waiting[0]['target']
        issue = entry['code']
        try:
            if target == 'tempo':
                issue = jira.get_issue(entry['code'])['id']
            # A block that failed before may have reached the server after all
            # (for example a timeout), so look before sending it again.
            already = (remote_worklogs(account, date)
                       if any(s['sync_status'] == 'failed' for s in waiting) else [])
        except (JiraError, TempoError) as error:
            for segment in waiting:
                db.mark_failed(segment['worklog_id'], str(error))
            return

        for segment in waiting:
            seconds = (segment['end_minute'] - segment['start_minute']) * 60
            match = next((w for w in already
                          if str(w['issue']) == str(issue)
                          and w['start_minute'] == segment['start_minute']
                          and w['timeSpentSeconds'] == seconds), None)
            if match:
                db.mark_synced(segment['worklog_id'], match['id'])
                continue
            started = at(date, segment['start_minute'])
            try:
                if target == 'jira':
                    created = jira.create_worklog(issue, started, seconds, entry['notes'])
                else:
                    created = tempo.create_worklog(
                        issue, account['accountId'], started, seconds, entry['notes'])
                db.mark_synced(segment['worklog_id'], created['id'])
            except (JiraError, TempoError) as error:
                logger.error('Worklog for %s failed: %s', entry['code'], error)
                db.mark_failed(segment['worklog_id'], str(error))

    def entry_status(segments):
        states = {s['sync_status'] for s in segments}
        if states == {'synced'}:
            return 'synced'
        if states == {'local'}:
            return 'local'
        if 'failed' in states:
            return 'partial' if 'synced' in states else 'failed'
        return 'pending'

    def present(entry):
        return {
            'id': entry['entry_id'],
            'date': entry['entry_date'],
            'projectKey': entry['project_key'],
            'projectName': entry['project_name'],
            'code': entry['code'],
            'codeName': entry['code_name'],
            'durationMinutes': entry['duration_minutes'],
            'duration': slots.format_duration(entry['duration_minutes']),
            'notes': entry['notes'],
            'status': entry_status(entry['segments']),
            'segments': [{
                'start': slots.format_clock(s['start_minute']),
                'end': slots.format_clock(s['end_minute']),
                'status': s['sync_status'],
                'target': s['target'],
                'externalId': s['external_id'],
                'error': s['error'],
            } for s in entry['segments']],
        }

    # -- pages --------------------------------------------------------------

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/health')
    def health():
        return jsonify({'status': 'ok', 'time': datetime.now(tz).isoformat()})

    @app.get('/health/api')
    def health_api():
        """Checks the credentials against the real services."""
        result = {'worklogTarget': cfg.WORKLOG_TARGET, 'jira': 'not used',
                  'tempo': 'not used'}
        account = None
        if jira is not None:
            try:
                account = jira.myself(refresh=True)
                result['jira'] = 'connected'
                result['jiraUser'] = account['displayName']
                result['jiraAddress'] = jira.base_url
            except JiraError as error:
                result['jira'] = f'failed: {error}'
        if tempo is not None:
            if account is None:
                result['tempo'] = 'not checked: Jira must connect first'
            else:
                try:
                    tempo.get_worklogs(account['accountId'],
                                       datetime.now(tz).date().isoformat())
                    result['tempo'] = 'connected'
                except TempoError as error:
                    result['tempo'] = f'failed: {error}'
        healthy = not any(str(result[k]).startswith(('failed', 'not checked'))
                          for k in ('jira', 'tempo'))
        return jsonify(result), (200 if healthy else 502)

    @app.get('/api/status')
    def status():
        payload = {
            'worklogTarget': cfg.WORKLOG_TARGET,
            'useMockData': cfg.USE_MOCK_DATA,
            'jiraSite': cfg.JIRA_INSTANCE_URL if jira is not None else None,
            'timezone': cfg.TIMEZONE,
            'today': datetime.now(tz).date().isoformat(),
            'workDay': {
                'start': slots.format_clock(cfg.WORK_START),
                'end': slots.format_clock(cfg.WORK_END),
                'lunchStart': slots.format_clock(cfg.LUNCH_START),
                'lunchEnd': slots.format_clock(cfg.LUNCH_END),
            },
            'user': None,
        }
        try:
            payload['user'] = current_user()[0]['displayName']
        except JiraError as error:
            payload['error'] = str(error)
        return jsonify(payload)

    # -- projects and codes -------------------------------------------------

    @app.get('/api/projects')
    def get_projects():
        projects, source, warning = list_projects()
        for project in projects:
            name = (f"{project.get('spaceName', project['key'])} - other work"
                    if project.get('other') else project['name'])
            db.upsert_project(project['key'], name)
        return jsonify({'projects': projects, 'source': source, 'warning': warning})

    @app.get('/api/projects/<project_key>/codes')
    def get_codes(project_key):
        if not PROJECT_KEY.match(project_key):
            raise BadRequest('That is not a valid project key.')
        codes, source, warning = list_codes(project_key)
        remember_codes(project_key, codes)
        return jsonify({'projectKey': project_key, 'codes': codes,
                        'source': source, 'warning': warning})

    # -- time entries -------------------------------------------------------

    def entry_fields(data):
        """(project_key, code, notes, minutes) from a submitted form, checked."""
        project_key = str(data.get('projectKey') or '').strip()
        code = str(data.get('code') or '').strip()
        notes = str(data.get('notes') or '').strip()
        if not PROJECT_KEY.match(project_key):
            raise BadRequest('Choose a project.')
        if not ISSUE_KEY.match(code):
            raise BadRequest('Choose a code or task.')
        if len(notes) > MAX_NOTES:
            raise BadRequest(f'Notes can be at most {MAX_NOTES} characters.')
        try:
            if 'durationMinutes' in data:
                duration = int(data['durationMinutes'])
            else:
                hours = int(data.get('hours') or 0)
                minutes = int(data.get('minutes') or 0)
                if hours < 0 or not 0 <= minutes <= 59:
                    raise ValueError
                duration = hours * 60 + minutes
        except (TypeError, ValueError):
            raise BadRequest('Duration must be whole hours and minutes (minutes 0-59).')
        if duration <= 0:
            raise BadRequest('Duration must be more than zero.')
        return project_key, code, notes, duration

    def busy_on(account, user_id, date):
        """(busy intervals, warning) for a day: what this app saved, plus what
        is already in Jira or Tempo (logged there directly, or by a script)."""
        reconcile(user_id, date)
        busy = [(s['start_minute'], s['end_minute'])
                for entry in db.get_entries_for_date(user_id, date.isoformat())
                for s in entry['segments']]
        warning = None
        if cfg.WORKLOG_TARGET != 'none':
            try:
                busy += [(w['start_minute'], w['end_minute'])
                         for w in remote_worklogs(account, date)]
            except (JiraError, TempoError) as error:
                warning = f'Could not read the time already logged for this day: {error}'
        return busy, warning

    def save_and_send(account, user_id, code_id, date, duration, notes, blocks):
        entry_id = db.create_entry(user_id, code_id, date.isoformat(), duration, notes,
                                   blocks, cfg.WORKLOG_TARGET)
        send_segments(db.get_entry(entry_id, user_id), account, date)
        return present(db.get_entry(entry_id, user_id))

    def parse_dates(values):
        """The list of days for a week or month entry: unique, sorted, at most 31."""
        if not isinstance(values, list) or not values:
            raise BadRequest('Choose at least one day.')
        dates = sorted({parse_date(str(v)) for v in values})
        if len(dates) > MAX_PERIOD_DAYS:
            raise BadRequest(f'At most {MAX_PERIOD_DAYS} days can be logged at once.')
        if (dates[-1] - dates[0]).days >= MAX_PERIOD_DAYS:
            raise BadRequest('The days must fall within one week or one month.')
        return dates

    @app.post('/api/time-entries')
    def create_time_entry():
        data = request.get_json(silent=True) or {}
        project_key, code, notes, duration = entry_fields(data)
        date = parse_date(data.get('date'))

        account, user_id = current_user()
        code_id = resolve_code(project_key, code)
        busy, warning = busy_on(account, user_id, date)
        try:
            blocks = slots.arrange(duration, busy, *day)
        except slots.NoCapacityError as error:
            raise BadRequest(str(error))

        entry = save_and_send(account, user_id, code_id, date, duration, notes, blocks)
        return jsonify({'entry': entry, 'warning': warning}), 201

    @app.post('/api/time-entries/bulk')
    def create_time_entries_for_period():
        """The same time on each of several days (a week or a month).

        Every day is checked before anything is saved: if one of them has no
        room, nothing is logged and the full days are listed.
        """
        data = request.get_json(silent=True) or {}
        project_key, code, notes, duration = entry_fields(data)
        dates = parse_dates(data.get('dates'))

        account, user_id = current_user()
        code_id = resolve_code(project_key, code)

        plans, full, warnings = [], [], []
        for date in dates:
            busy, warning = busy_on(account, user_id, date)
            if warning:
                warnings.append(f'{date.isoformat()}: {warning}')
            try:
                plans.append((date, slots.arrange(duration, busy, *day)))
            except slots.NoCapacityError as error:
                full.append({'date': date.isoformat(), 'freeMinutes': error.available,
                             'free': slots.format_duration(error.available)})
        if full:
            days = ', '.join(f"{d['date']} ({d['free']} free)" for d in full)
            return jsonify({
                'error': (f'Nothing was logged. Not enough free time for '
                          f'{slots.format_duration(duration)} on: {days}.'),
                'fullDays': full}), 400

        entries = [save_and_send(account, user_id, code_id, date, duration, notes, blocks)
                   for date, blocks in plans]
        total = duration * len(entries)
        return jsonify({
            'entries': entries,
            'days': len(entries),
            'totalMinutes': total,
            'total': slots.format_duration(total),
            'warning': ' '.join(warnings) or None,
        }), 201

    @app.post('/api/time-entries/<int:entry_id>/retry')
    def retry_time_entry(entry_id):
        account, user_id = current_user()
        entry = db.get_entry(entry_id, user_id)
        if entry is None:
            return jsonify({'error': 'Time entry not found.'}), 404
        send_segments(entry, account, parse_date(entry['entry_date']))
        return jsonify({'entry': present(db.get_entry(entry_id, user_id))})

    def day_detail(account, user_id, date):
        """Everything on one day: this app's entries, worklogs made elsewhere,
        the busy intervals, and a warning if Jira/Tempo could not be read."""
        changes_warning = reconcile(user_id, date)
        entries = db.get_entries_for_date(user_id, date.isoformat())

        mine = {s['external_id'] for e in entries for s in e['segments'] if s['external_id']}
        busy = [(s['start_minute'], s['end_minute']) for e in entries for s in e['segments']]
        others, warning = [], None
        if cfg.WORKLOG_TARGET != 'none':
            try:
                for item in remote_worklogs(account, date):
                    busy.append((item['start_minute'], item['end_minute']))
                    if item['id'] not in mine:
                        others.append({
                            'code': item.get('issueKey') or f"issue {item['issue']}",
                            'codeName': item.get('issueSummary', ''),
                            'start': slots.format_clock(item['start_minute']),
                            'end': slots.format_clock(item['end_minute']),
                            'durationMinutes': item['end_minute'] - item['start_minute'],
                            'notes': item.get('comment', ''),
                        })
            except (JiraError, TempoError) as error:
                warning = f'Could not read the time already logged for this day: {error}'
        logged = sum(end - start for start, end in slots.merge(busy))
        free = slots.free_minutes(busy, *day)
        return {
            'date': date.isoformat(),
            'entries': [present(e) for e in entries],
            'others': sorted(others, key=lambda o: o['start']),
            'loggedMinutes': logged,
            'logged': slots.format_duration(logged),
            'freeMinutes': free,
            'free': slots.format_duration(free),
            'warning': warning or changes_warning,
        }

    @app.get('/api/time-entries')
    def get_time_entries():
        date = parse_date(request.args.get('date') or datetime.now(tz).date().isoformat())
        account, user_id = current_user()
        return jsonify(day_detail(account, user_id, date))

    @app.get('/api/time-entries/days')
    def get_period_overview():
        """Logged and free time for each day from `from` to `to` (a week or a month)."""
        date_from = parse_date(request.args.get('from'))
        date_to = parse_date(request.args.get('to'))
        if date_to < date_from:
            raise BadRequest('The end date must not be before the start date.')
        if (date_to - date_from).days >= MAX_PERIOD_DAYS:
            raise BadRequest(f'At most {MAX_PERIOD_DAYS} days can be shown at once.')

        account, user_id = current_user()
        days, warnings = [], []
        date = date_from
        while date <= date_to:
            detail = day_detail(account, user_id, date)
            warning = detail.pop('warning')
            if warning and warning not in warnings:
                warnings.append(warning)
            detail['weekday'] = date.isoweekday()      # 1 = Monday ... 7 = Sunday
            days.append(detail)
            date += timedelta(days=1)

        logged = sum(d['loggedMinutes'] for d in days)
        return jsonify({
            'from': date_from.isoformat(), 'to': date_to.isoformat(),
            'days': days,
            'loggedMinutes': logged, 'logged': slots.format_duration(logged),
            'warning': ' '.join(warnings) or None,
        })

    # -- favourite codes ----------------------------------------------------

    def favourite_code(data):
        project_key = str(data.get('projectKey') or '').strip()
        code = str(data.get('code') or '').strip()
        if not PROJECT_KEY.match(project_key):
            raise BadRequest('Choose a project.')
        if not ISSUE_KEY.match(code):
            raise BadRequest('Choose a code or task.')
        return resolve_code(project_key, code)

    def favourites_of(user_id):
        return [{'projectKey': f['project_key'], 'projectName': f['project_name'],
                 'code': f['code'], 'codeName': f['code_name']}
                for f in db.get_favourites(user_id)]

    @app.get('/api/favourites')
    def get_favourites():
        _, user_id = current_user()
        return jsonify({'favourites': favourites_of(user_id)})

    @app.post('/api/favourites')
    def add_favourite():
        data = request.get_json(silent=True) or {}
        _, user_id = current_user()
        db.add_favourite(user_id, favourite_code(data))
        return jsonify({'favourites': favourites_of(user_id)})

    @app.delete('/api/favourites')
    def remove_favourite():
        data = request.get_json(silent=True) or {}
        _, user_id = current_user()
        db.remove_favourite(user_id, favourite_code(data))
        return jsonify({'favourites': favourites_of(user_id)})

    @app.get('/api/reports/summary')
    def report_summary():
        today = datetime.now(tz).date()
        date_from = parse_date(request.args.get('from') or today.replace(day=1).isoformat())
        date_to = parse_date(request.args.get('to') or today.isoformat())
        _, user_id = current_user()
        summary = db.summary(user_id, date_from.isoformat(), date_to.isoformat())
        return jsonify({'from': date_from.isoformat(), 'to': date_to.isoformat(), **summary})

    # -- errors -------------------------------------------------------------

    @app.errorhandler(BadRequest)
    def bad_request(error):
        return jsonify({'error': str(error)}), 400

    @app.errorhandler(JiraError)
    def jira_failed(error):
        logger.error('Jira error: %s', error)
        return jsonify({'error': str(error)}), 502

    @app.errorhandler(404)
    def not_found(_error):
        return jsonify({'error': 'Not found.'}), 404

    @app.errorhandler(500)
    def server_error(error):
        logger.exception('Unhandled error: %s', error)
        return jsonify({'error': 'Something went wrong on the server. See the server log.'}), 500

    return app


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        cfg = Config.from_env().validate()
        app = create_app(cfg)
    except ValueError as error:
        print(error)
        sys.exit(1)

    print('Time Tracking Interface')
    print(f'  Open:            http://localhost:{cfg.PORT}')
    print(f'  Projects/codes:  {"data/*.json files" if cfg.USE_MOCK_DATA else "live from Jira"}')
    print(f'  Time is sent to: {cfg.WORKLOG_TARGET}')
    if cfg.needs_jira:
        print(f'  Jira site:       {cfg.JIRA_INSTANCE_URL}')
    print(f'  Check logins at: http://localhost:{cfg.PORT}/health/api')
    app.run(host=cfg.HOST, port=cfg.PORT, debug=cfg.DEBUG)


if __name__ == '__main__':
    main()
