"""Jira Cloud REST API v3 client.

Every request uses Basic authentication with the account email and an API
token. Atlassian has two kinds of API token, and each has its own address:

  token without scopes   {site}/rest/api/3/<resource>
  token with scopes      https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3/<resource>

The client starts with the site address. If Jira rejects the login there, it
tries the second address once and then keeps using whichever one worked.
"""

import json
import os

import requests

API_PATH = '/rest/api/3'
GATEWAY = 'https://api.atlassian.com'
SCOPES = 'read:jira-work, write:jira-work and read:jira-user'

OTHER_WORK = 'Other work (not under a project)'
# Only used if Jira does not say which issue types sit above ordinary tasks.
FALLBACK_TOP_TYPES = {'epic', 'initiative', 'theme', 'feature', 'program'}
MAX_DEPTH = 4
MAX_CODES = 500
MAX_STANDALONE = 200


class JiraError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def text_to_adf(text):
    """Jira v3 only accepts comments in Atlassian Document Format."""
    return {
        'type': 'doc',
        'version': 1,
        'content': [{
            'type': 'paragraph',
            'content': [{'type': 'text', 'text': text}],
        }],
    }


def adf_to_text(node):
    if not isinstance(node, dict):
        return node if isinstance(node, str) else ''
    if node.get('type') == 'text':
        return node.get('text', '')
    return ' '.join(filter(None, (adf_to_text(c) for c in node.get('content', []))))


def _issue_order(issue):
    prefix, _, number = issue['key'].rpartition('-')
    return (prefix, int(number) if number.isdigit() else 0)


def categorise(name, issue_type=''):
    label = f'{name} {issue_type}'.lower()
    if 'meeting' in label:
        return 'meetings'
    if 'training' in label:
        return 'training'
    return 'tasks'


class JiraAPI:
    def __init__(self, site, email, token, cloud_id='', gateway=GATEWAY, timeout=20):
        self.site = site.rstrip('/')
        self.site_base = self.site + API_PATH
        self.base_url = self.site_base
        self.cloud_id = cloud_id
        self.gateway = gateway.rstrip('/')
        self.timeout = timeout
        self.session = requests.Session()
        self.session.auth = (email, token)
        self.session.headers.update({'Accept': 'application/json'})
        self._route_confirmed = False
        self._myself = None
        self._top_types = None

    # -- transport ----------------------------------------------------------

    @property
    def route(self):
        return 'site' if self.base_url == self.site_base else 'api.atlassian.com'

    def _gateway_base(self):
        """The address for tokens with scopes. Looks up the cloud id if needed."""
        if not self.cloud_id:
            try:
                reply = requests.get(self.site + '/_edge/tenant_info', timeout=self.timeout)
                self.cloud_id = reply.json().get('cloudId', '') if reply.ok else ''
            except (requests.RequestException, ValueError):
                self.cloud_id = ''
        if not self.cloud_id:
            return None
        return f'{self.gateway}/ex/jira/{self.cloud_id}{API_PATH}'

    def _send(self, method, base, path, **kwargs):
        try:
            return self.session.request(method, base + path, timeout=self.timeout, **kwargs)
        except requests.RequestException as error:
            raise JiraError(f'Could not reach Jira at {self.site}: {error}')

    def _request(self, method, path, **kwargs):
        response = self._send(method, self.base_url, path, **kwargs)

        if (response.status_code == 401 and not self._route_confirmed
                and self.base_url == self.site_base):
            other = self._gateway_base()
            if other:
                second = self._send(method, other, path, **kwargs)
                if second.status_code != 401:
                    self.base_url = other
                    response = second

        if response.status_code >= 400:
            raise JiraError(self._describe(response, method, path), response.status_code)
        self._route_confirmed = True
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise JiraError(
                f'Jira returned something that is not JSON for {method} {path}. '
                'Check JIRA_INSTANCE_URL.', response.status_code)

    def _describe(self, response, method, path):
        detail = ''
        try:
            body = response.json()
            messages = list(body.get('errorMessages') or [])
            messages += [f'{k}: {v}' for k, v in (body.get('errors') or {}).items()]
            detail = '; '.join(messages) or body.get('message', '')
        except (ValueError, AttributeError):
            detail = response.text[:200]

        scoped = self.route != 'site'
        hints = {
            401: 'Jira rejected the login on both of its addresses. Check that JIRA_USERNAME '
                 'is your Atlassian email and that JIRA_API_TOKEN is complete and not expired',
            403: (f'The API token is missing a scope. A token with scopes needs {SCOPES}'
                  if scoped else 'This account is not allowed to do that in Jira'),
            404: 'Jira could not find it. Check the issue key, and that this account can see it',
        }
        hint = hints.get(response.status_code, '')
        parts = [f'Jira {response.status_code} on {method} {path}', hint, detail]
        return '. '.join(p.rstrip('.') for p in parts if p) + '.'

    # -- account ------------------------------------------------------------

    def myself(self, refresh=False):
        """The account the API token belongs to. Worklogs are logged as it."""
        if self._myself is None or refresh:
            data = self._request('GET', '/myself')
            self._myself = {
                'accountId': data['accountId'],
                'displayName': data.get('displayName', ''),
                'email': data.get('emailAddress', ''),
            }
        return self._myself

    # -- projects and issues ------------------------------------------------
    #
    # Jira calls the big containers "spaces" (ICT, ICC ...). Inside a space,
    # the work the company calls a project is the top of the issue hierarchy
    # (ICT-82, ICC-95) and time is logged on the work beneath it. Spaces are
    # only used as headings, and for work that is not under any project.

    def get_spaces(self):
        spaces = []
        start_at = 0
        while True:
            page = self._request('GET', '/project/search', params={
                'startAt': start_at, 'maxResults': 50, 'orderBy': 'name'})
            values = page.get('values', [])
            spaces += [{'id': str(p['id']), 'key': p['key'], 'name': p['name']}
                       for p in values]
            if page.get('isLast', True) or not values:
                return spaces
            start_at += len(values)

    def _top_type_ids(self):
        """Ids of the issue types that sit above ordinary tasks (epics, initiatives ...)."""
        if self._top_types is None:
            ids = set()
            for item in self._request('GET', '/issuetype') or []:
                level = item.get('hierarchyLevel')
                if level is None:
                    top = (item.get('name') or '').strip().lower() in FALLBACK_TOP_TYPES
                else:
                    top = level >= 1
                if top:
                    ids.add(str(item['id']))
            self._top_types = sorted(ids, key=int)
        return self._top_types

    def _search(self, jql, fields, limit=1000):
        issues = []
        token = None
        while len(issues) < limit:
            body = {'jql': jql, 'fields': fields, 'maxResults': 100}
            if token:
                body['nextPageToken'] = token
            page = self._request('POST', '/search/jql', json=body)
            issues += page.get('issues', [])
            token = page.get('nextPageToken')
            if not token:
                break
        return issues

    def _ranked_search(self, jql, fields):
        """In the order Jira shows them (rank); by key if rank is not available."""
        try:
            return self._search(jql + ' ORDER BY Rank ASC', fields, MAX_CODES)
        except JiraError as error:
            if error.status != 400:
                raise
            return self._search(jql + ' ORDER BY key ASC', fields, MAX_CODES)

    def get_projects(self):
        """Every project (top of the hierarchy), grouped under its space.

        Each space also gets an "Other work" entry for items that are not
        under a project, such as a standalone meeting or training task.
        """
        names = {s['key']: s['name'] for s in self.get_spaces()}
        tops = self._top_type_ids()
        roots = []
        if tops:
            roots = self._search(
                f'issuetype in ({", ".join(tops)}) AND parent is EMPTY ORDER BY key ASC',
                ['summary', 'project'])

        by_space = {}
        for issue in roots:
            space = (issue.get('fields') or {}).get('project') or {}
            key = space.get('key') or issue['key'].rsplit('-', 1)[0]
            names.setdefault(key, space.get('name') or key)
            by_space.setdefault(key, []).append(issue)

        projects = []
        for key in sorted(names, key=lambda k: names[k].lower()):
            for issue in sorted(by_space.get(key, []), key=_issue_order):
                projects.append({'key': issue['key'], 'name': issue['fields']['summary'],
                                 'space': key, 'spaceName': names[key]})
            projects.append({'key': key, 'name': OTHER_WORK, 'space': key,
                             'spaceName': names[key], 'other': True})
        return projects

    def get_codes(self, project_key):
        """What time can be logged on for a project, as a list in display order.

        project_key is a project such as ICT-82 (everything beneath it, with
        its nesting depth) or a space key such as ICT (that space's standalone
        items).
        """
        if '-' in project_key:
            items = self._descendants(project_key)
            if not items:
                # A project with nothing beneath it is logged on directly.
                issue = self.get_issue(project_key)
                items = [{'code': issue['key'], 'name': issue['summary'], 'depth': 0}]
            return items
        return self._standalone(project_key)

    def _descendants(self, root_key):
        """Every issue beneath root_key, depth first, in Jira's order.

        Jira's `parent` only returns direct children, so go down one level
        at a time.
        """
        children = {}
        seen = {root_key}
        frontier = [root_key]
        total = 0
        for _ in range(MAX_DEPTH):
            found = []
            for i in range(0, len(frontier), 40):
                chunk = frontier[i:i + 40]
                found += self._ranked_search(
                    f'parent in ({", ".join(chunk)})', ['summary', 'parent'])
            found = [issue for issue in found if issue['key'] not in seen]
            if not found:
                break
            for issue in found:
                seen.add(issue['key'])
                fields = issue.get('fields') or {}
                parent = (fields.get('parent') or {}).get('key')
                children.setdefault(parent, []).append(
                    {'code': issue['key'], 'name': fields.get('summary', '')})
            total += len(found)
            frontier = [issue['key'] for issue in found]
            if total >= MAX_CODES:
                break

        items = []

        def walk(parent, depth):
            for child in children.get(parent, []):
                items.append(dict(child, depth=depth))
                walk(child['code'], depth + 1)

        walk(root_key, 0)
        return items

    def _standalone(self, space_key):
        """Items in a space that are not under any project (most recent first)."""
        clauses = [f'project = "{space_key}"', 'parent is EMPTY']
        tops = self._top_type_ids()
        if tops:
            clauses.append(f'issuetype not in ({", ".join(tops)})')
        jql = ' AND '.join(clauses) + ' ORDER BY updated DESC'
        items = []
        for issue in self._search(jql, ['summary', 'issuetype'], MAX_STANDALONE)[:MAX_STANDALONE]:
            fields = issue.get('fields') or {}
            name = fields.get('summary', '')
            items.append({'code': issue['key'], 'name': name, 'depth': 0,
                          'group': categorise(name, (fields.get('issuetype') or {}).get('name', ''))})
        return items

    def get_issue(self, issue_key):
        data = self._request('GET', f'/issue/{issue_key}', params={'fields': 'summary'})
        return {'id': data['id'], 'key': data['key'],
                'summary': data.get('fields', {}).get('summary', '')}

    # -- worklogs -----------------------------------------------------------

    def create_worklog(self, issue_key, started, seconds, comment=''):
        """Log time on an issue. `started` must be a timezone-aware datetime."""
        payload = {
            # Jira wants milliseconds and an offset without a colon: +0200
            'started': started.strftime('%Y-%m-%dT%H:%M:%S.000%z'),
            'timeSpentSeconds': int(seconds),
        }
        if comment:
            payload['comment'] = text_to_adf(comment)
        data = self._request('POST', f'/issue/{issue_key}/worklog', json=payload)
        return {'id': str(data['id']), 'started': data.get('started'),
                'timeSpentSeconds': data.get('timeSpentSeconds')}

    def get_worklog(self, issue_key, worklog_id):
        """One worklog as it is in Jira now, or None if it has been deleted."""
        try:
            data = self._request('GET', f'/issue/{issue_key}/worklog/{worklog_id}')
        except JiraError as error:
            if error.status == 404:
                return None
            raise
        return {'id': str(data['id']), 'started': data['started'],
                'timeSpentSeconds': int(data['timeSpentSeconds'])}

    def get_my_worklogs(self, day_start, day_end):
        """My worklogs that start between two timezone-aware datetimes."""
        account_id = self.myself()['accountId']
        date = day_start.strftime('%Y-%m-%d')
        jql = f'worklogAuthor = currentUser() AND worklogDate = "{date}"'
        after = int(day_start.timestamp() * 1000) - 1
        before = int(day_end.timestamp() * 1000)

        worklogs = []
        for issue in self._search(jql, ['summary']):
            key = issue['key']
            start_at = 0
            while True:
                page = self._request('GET', f'/issue/{key}/worklog', params={
                    'startedAfter': after, 'startedBefore': before,
                    'startAt': start_at, 'maxResults': 100})
                items = page.get('worklogs', [])
                for item in items:
                    if (item.get('author') or {}).get('accountId') != account_id:
                        continue
                    worklogs.append({
                        'id': str(item['id']),
                        'issueKey': key,
                        'issueSummary': issue.get('fields', {}).get('summary', ''),
                        'started': item['started'],
                        'timeSpentSeconds': int(item['timeSpentSeconds']),
                        'comment': adf_to_text(item.get('comment')),
                    })
                start_at += len(items)
                if not items or start_at >= page.get('total', 0):
                    break
        return worklogs


# -- data/projects.json and data/codes.json ---------------------------------
# Same shapes as the live Jira client returns, so the page cannot tell them apart.

def load_mock_projects(data_dir):
    with open(os.path.join(data_dir, 'projects.json'), encoding='utf-8') as handle:
        return json.load(handle)['projects']


def load_mock_codes(data_dir, project_key):
    with open(os.path.join(data_dir, 'codes.json'), encoding='utf-8') as handle:
        items = json.load(handle).get(project_key, [])
    return [dict(item, depth=item.get('depth', 0)) for item in items]
