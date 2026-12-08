"""A local stand-in for Jira Cloud and Tempo, used only by the tests.

It answers on the same paths as the real services and rejects the same
mistakes (wrong login, plain-text comments, badly formatted timestamps), so
the tests exercise the real HTTP requests the application makes.
"""

import base64
import logging
import re
import threading
from datetime import datetime

from flask import Blueprint, Flask, jsonify, request
from werkzeug.serving import make_server

EMAIL = 'tester@example.com'
TOKEN = 'jira-token'
TEMPO_TOKEN = 'tempo-token'
ACCOUNT_ID = '712020:test-account'
CLOUD_ID = 'cloud-1234'
GATEWAY_PREFIX = f'/ex/jira/{CLOUD_ID}/rest/api/3'
logging.getLogger('werkzeug').setLevel(logging.ERROR)
logging.getLogger('time_tracking').setLevel(logging.CRITICAL)

STARTED = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d{4}$')

SPACES = [
    {'id': '10001', 'key': 'ICT', 'name': 'ACME: Creatio Team'},
    {'id': '10002', 'key': 'INT', 'name': 'ACME: Internal Issues'},
    {'id': '10003', 'key': 'ICC', 'name': 'ACME: Creatio CRM'},
]
# Jira's hierarchy levels: 2 = Initiative, 1 = Epic, 0 = Task, -1 = Subtask.
TYPES = [
    {'id': '10000', 'name': 'Initiative', 'hierarchyLevel': 2},
    {'id': '10001', 'name': 'Epic', 'hierarchyLevel': 1},
    {'id': '10002', 'name': 'Task', 'hierarchyLevel': 0},
    {'id': '10003', 'name': 'Subtask', 'hierarchyLevel': -1},
]
TYPE_ID = {t['name']: t['id'] for t in TYPES}


def _issue(number, summary, kind, parent=None):
    return {'id': str(20000 + number), 'summary': summary, 'type': kind, 'parent': parent}


# Insertion order is the rank order Jira would show.
ISSUES = {
    # The project ICT-82, with work beneath it three levels deep.
    'ICT-82': _issue(82, 'Creatio rebuild', 'Initiative'),
    'ICT-290': _issue(290, 'Setup', 'Epic', 'ICT-82'),
    'ICT-293': _issue(293, 'Bind all data', 'Task', 'ICT-290'),
    'ICT-292': _issue(292, 'Workspace for Sales and Marketing', 'Task', 'ICT-290'),
    'ICT-291': _issue(291, 'RBAC', 'Task', 'ICT-290'),
    'ICT-87': _issue(87, 'CRM (C360, Leads, Workflow)', 'Epic', 'ICT-82'),
    'ICT-92': _issue(92, 'Contacts', 'Task', 'ICT-87'),
    'ICT-94': _issue(94, 'Contact form fields', 'Subtask', 'ICT-92'),
    # Items that are not under any project.
    'ICT-71': _issue(71, 'Creatio Training', 'Task'),
    'INT-4': _issue(4, 'Internal Meeting', 'Task'),
    # A second project with two epics.
    'ICC-95': _issue(95, 'Internal CRM Solution_PRODUCT', 'Initiative'),
    'ICC-52': _issue(52, '[Internal] Fix Environment', 'Epic', 'ICC-95'),
    'ICC-51': _issue(51, '[Internal] Build Projects Section', 'Epic', 'ICC-95'),
    'ICC-79': _issue(79, 'Environment checks', 'Task', 'ICC-52'),
    'ICC-80': _issue(80, 'Projects list', 'Task', 'ICC-51'),
    'ICC-81': _issue(81, 'Projects form', 'Task', 'ICC-51'),
    # An epic that sits under no initiative is a project of its own.
    'ICC-39': _issue(39, 'Epic test', 'Epic'),
}


class FakeServices:
    def __init__(self):
        self.worklogs = []          # Jira worklogs
        self.tempo_worklogs = []
        self.fail_posts = 0         # next N worklog POSTs fail before saving
        self.lose_responses = 0     # next N worklog POSTs save, then answer 500
        self.fail_reads = False     # True: reading a single worklog answers 500
        self.no_rank = False        # True: ORDER BY Rank is refused (400)
        self.no_hierarchy = False   # True: issue types come without hierarchyLevel
        self.scoped_token = False   # True: the token only works on the gateway address
        self.scopes = {'read:jira-work', 'write:jira-work', 'read:jira-user'}
        self.requests = []          # (method, path) of every call
        self._next_id = 5000
        self.app = self._build()
        self._server = make_server('127.0.0.1', 0, self.app, threaded=True)
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    def add_worklog(self, issue_key, started, seconds, account_id=ACCOUNT_ID):
        """Put a worklog straight into 'Jira', as if logged outside the app."""
        self._next_id += 1
        self.worklogs.append({
            'id': str(self._next_id), 'issueKey': issue_key, 'started': started,
            'timeSpentSeconds': seconds, 'author': {'accountId': account_id}})

    def _build(self):
        app = Flask(__name__)
        fake = self

        @app.before_request
        def check_login():
            fake.requests.append((request.method, request.path))
            header = request.headers.get('Authorization', '')
            on_site = request.path.startswith('/rest/api/3/')
            on_gateway = request.path.startswith(GATEWAY_PREFIX + '/')
            if on_site or on_gateway:
                expected = 'Basic ' + base64.b64encode(f'{EMAIL}:{TOKEN}'.encode()).decode()
                if header != expected or on_site == fake.scoped_token:
                    return jsonify({'errorMessages': [
                        'Client must be authenticated to access this resource.']}), 401
                if on_gateway:
                    if request.path.endswith('/myself'):
                        needed = 'read:jira-user'
                    elif request.method == 'POST' and request.path.endswith('/worklog'):
                        needed = 'write:jira-work'
                    else:
                        needed = 'read:jira-work'
                    if needed not in fake.scopes:
                        return jsonify({'message': 'Unauthorized; scope does not match'}), 403
            elif request.path.startswith('/4/'):
                if header != f'Bearer {TEMPO_TOKEN}':
                    return jsonify({'errors': [{'message': 'Unauthorized'}]}), 401
            return None

        @app.get('/_edge/tenant_info')
        def tenant_info():
            return jsonify({'cloudId': CLOUD_ID})

        # ---- Jira (same routes on the site address and the gateway address) --
        jira = Blueprint('jira', __name__)

        @jira.get('/myself')
        def myself():
            return jsonify({'accountId': ACCOUNT_ID, 'displayName': 'Test User',
                            'emailAddress': EMAIL})

        @jira.get('/project/search')
        def project_search():
            start = int(request.args.get('startAt', 0))
            size = int(request.args.get('maxResults', 50))
            page = SPACES[start:start + size]
            return jsonify({'values': page, 'isLast': start + size >= len(SPACES),
                            'total': len(SPACES)})

        @jira.get('/issuetype')
        def issue_types():
            if fake.no_hierarchy:
                return jsonify([{k: v for k, v in t.items() if k != 'hierarchyLevel'}
                                for t in TYPES])
            return jsonify(TYPES)

        def as_result(key):
            item = ISSUES[key]
            fields = {'summary': item['summary'],
                      'issuetype': {'id': TYPE_ID[item['type']], 'name': item['type']},
                      'project': next(x for x in SPACES if x['key'] == key.rsplit('-', 1)[0])}
            if item['parent']:
                fields['parent'] = {'key': item['parent'],
                                    'fields': {'summary': ISSUES[item['parent']]['summary']}}
            return {'id': item['id'], 'key': key, 'fields': fields}

        @jira.post('/search/jql')
        def search():
            jql = request.get_json()['jql']
            if 'ORDER BY Rank' in jql and fake.no_rank:
                return jsonify({'errorMessages': ["Field 'Rank' does not exist"]}), 400
            keys = list(ISSUES)

            tops = re.search(r'issuetype in \(([\d, ]+)\)', jql)
            not_tops = re.search(r'issuetype not in \(([\d, ]+)\)', jql)
            parents = re.search(r'parent in \(([\w\-, ]+)\)', jql)
            space = re.search(r'project = "(\w+)"', jql)
            day = re.search(r'worklogDate = "([\d-]+)"', jql)

            if day:
                keys = sorted({w['issueKey'] for w in fake.worklogs
                               if w['started'].startswith(day.group(1))})
            else:
                if not (tops or not_tops or parents or space):
                    return jsonify({'errorMessages': ['Unsupported JQL']}), 400
                if parents:
                    wanted = {x.strip() for x in parents.group(1).split(',')}
                    keys = [k for k in keys if ISSUES[k]['parent'] in wanted]
                if 'parent is EMPTY' in jql:
                    keys = [k for k in keys if not ISSUES[k]['parent']]
                if tops:
                    ids = {x.strip() for x in tops.group(1).split(',')}
                    keys = [k for k in keys if TYPE_ID[ISSUES[k]['type']] in ids]
                if not_tops:
                    ids = {x.strip() for x in not_tops.group(1).split(',')}
                    keys = [k for k in keys if TYPE_ID[ISSUES[k]['type']] not in ids]
                if space:
                    keys = [k for k in keys if k.startswith(space.group(1) + '-')]
                if 'ORDER BY key' in jql:
                    keys.sort(key=lambda k: (k.rsplit('-', 1)[0], int(k.rsplit('-', 1)[1])))
            return jsonify({'issues': [as_result(k) for k in keys]})

        @jira.get('/issue/<key>')
        def issue(key):
            if key not in ISSUES:
                return jsonify({'errorMessages': ['Issue does not exist']}), 404
            return jsonify({'id': ISSUES[key]['id'], 'key': key,
                            'fields': {'summary': ISSUES[key]['summary']}})

        @jira.get('/issue/<key>/worklog')
        def list_worklogs(key):
            after = int(request.args.get('startedAfter', 0))
            before = int(request.args.get('startedBefore', 10 ** 15))
            found = []
            for item in fake.worklogs:
                stamp = datetime.strptime(
                    item['started'], '%Y-%m-%dT%H:%M:%S.%f%z').timestamp() * 1000
                if item['issueKey'] == key and after < stamp < before:
                    found.append(item)
            return jsonify({'worklogs': found, 'total': len(found), 'startAt': 0})

        @jira.get('/issue/<key>/worklog/<worklog_id>')
        def one_worklog(key, worklog_id):
            if fake.fail_reads:
                return jsonify({'errorMessages': ['Internal error']}), 500
            for item in fake.worklogs:
                if item['issueKey'] == key and item['id'] == worklog_id:
                    return jsonify(item)
            return jsonify({'errorMessages': ['Cannot find worklog with id']}), 404

        @jira.post('/issue/<key>/worklog')
        def create_worklog(key):
            if key not in ISSUES:
                return jsonify({'errorMessages': ['Issue does not exist']}), 404
            if fake.fail_posts > 0:
                fake.fail_posts -= 1
                return jsonify({'errorMessages': ['Service unavailable']}), 503

            body = request.get_json()
            errors = {}
            if not STARTED.match(str(body.get('started', ''))):
                errors['started'] = 'Wrong date format'
            if not isinstance(body.get('timeSpentSeconds'), int) or body['timeSpentSeconds'] < 60:
                errors['timeSpentSeconds'] = 'Must be a whole number of at least 60'
            comment = body.get('comment')
            if comment is not None and not (isinstance(comment, dict)
                                            and comment.get('type') == 'doc'):
                errors['comment'] = 'Comment must be Atlassian Document Format'
            if errors:
                return jsonify({'errorMessages': [], 'errors': errors}), 400

            fake._next_id += 1
            saved = {'id': str(fake._next_id), 'issueKey': key, 'started': body['started'],
                     'timeSpentSeconds': body['timeSpentSeconds'], 'comment': comment,
                     'author': {'accountId': ACCOUNT_ID}}
            fake.worklogs.append(saved)
            if fake.lose_responses > 0:
                fake.lose_responses -= 1
                return jsonify({'errorMessages': ['Gateway timeout']}), 504
            return jsonify(saved), 201

        app.register_blueprint(jira, url_prefix='/rest/api/3', name='site')
        app.register_blueprint(jira, url_prefix=GATEWAY_PREFIX, name='gateway')

        # ---- Tempo ---------------------------------------------------------

        @app.post('/4/worklogs')
        def tempo_create():
            body = request.get_json()
            problems = []
            if not isinstance(body.get('issueId'), int):
                problems.append('issueId must be the numeric issue id')
            if body.get('authorAccountId') != ACCOUNT_ID:
                problems.append('authorAccountId is not a known account')
            if not re.match(r'^\d\d:\d\d:\d\d$', str(body.get('startTime', ''))):
                problems.append('startTime must be HH:MM:SS')
            if problems:
                return jsonify({'errors': [{'message': p} for p in problems]}), 400
            fake._next_id += 1
            saved = dict(body, tempoWorklogId=fake._next_id, issue={'id': body['issueId']})
            fake.tempo_worklogs.append(saved)
            return jsonify(saved), 200

        @app.get('/4/worklogs/<int:worklog_id>')
        def tempo_one(worklog_id):
            for item in fake.tempo_worklogs:
                if item['tempoWorklogId'] == worklog_id:
                    return jsonify(item)
            return jsonify({'errors': [{'message': 'Worklog not found'}]}), 404

        @app.get('/4/worklogs/user/<account_id>')
        def tempo_list(account_id):
            day = request.args.get('from')
            found = [w for w in fake.tempo_worklogs
                     if w['authorAccountId'] == account_id and w['startDate'] == day]
            return jsonify({'results': found, 'metadata': {'count': len(found)}})

        return app
