"""Tempo Cloud REST API v4 client.

Only used when WORKLOG_TARGET=tempo. The default target is Jira, because
Tempo reads worklogs that are created through Jira.

Differences from the Jira API that matter here:
  - the address is https://api.tempo.io/4 (not the Jira site)
  - authentication is a Bearer token created in Tempo > Settings > API integration
  - a worklog needs the numeric Jira issue id (not the key such as ICT-82)
    and the Atlassian account id of the author
"""

import requests


class TempoError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class TempoAPI:
    def __init__(self, base_url, token, timeout=20):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
        })

    def _request(self, method, path, **kwargs):
        url = self.base_url + path
        try:
            response = self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as error:
            raise TempoError(f'Could not reach Tempo at {self.base_url}: {error}')

        if response.status_code >= 400:
            try:
                errors = response.json().get('errors') or []
                detail = '; '.join(e.get('message', '') for e in errors)
            except (ValueError, AttributeError):
                detail = response.text[:200]
            hint = ''
            if response.status_code == 401:
                hint = (' Tempo rejected the token. It must be a Tempo API token '
                        '(not the Jira one) that has not expired or been revoked.')
            raise TempoError(
                f'Tempo {response.status_code} on {method} {path}.{hint} {detail}'.strip(),
                response.status_code)
        return response.json() if response.content else None

    def create_worklog(self, issue_id, account_id, started, seconds, comment=''):
        """`started` is a datetime in the user's own time zone."""
        payload = {
            'issueId': int(issue_id),
            'authorAccountId': account_id,
            'startDate': started.strftime('%Y-%m-%d'),
            'startTime': started.strftime('%H:%M:%S'),
            'timeSpentSeconds': int(seconds),
        }
        if comment:
            payload['description'] = comment
        data = self._request('POST', '/worklogs', json=payload)
        return {'id': str(data['tempoWorklogId'])}

    def get_worklog(self, worklog_id):
        """One worklog as it is in Tempo now, or None if it has been deleted."""
        try:
            data = self._request('GET', f'/worklogs/{worklog_id}')
        except TempoError as error:
            if error.status == 404:
                return None
            raise
        return {'id': str(data['tempoWorklogId']), 'startDate': data['startDate'],
                'startTime': data.get('startTime', '00:00:00'),
                'timeSpentSeconds': int(data['timeSpentSeconds'])}

    def get_worklogs(self, account_id, date):
        """One user's worklogs for one date (YYYY-MM-DD)."""
        worklogs = []
        offset = 0
        while True:
            page = self._request('GET', f'/worklogs/user/{account_id}', params={
                'from': date, 'to': date, 'offset': offset, 'limit': 100})
            results = page.get('results', [])
            for item in results:
                worklogs.append({
                    'id': str(item['tempoWorklogId']),
                    'issueId': str((item.get('issue') or {}).get('id', '')),
                    'startDate': item['startDate'],
                    'startTime': item.get('startTime', '00:00:00'),
                    'timeSpentSeconds': int(item['timeSpentSeconds']),
                    'comment': item.get('description', ''),
                })
            offset += len(results)
            if not results or not (page.get('metadata') or {}).get('next'):
                return worklogs
