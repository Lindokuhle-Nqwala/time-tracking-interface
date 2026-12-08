"""Settings for the Time Tracking Interface, read from the .env file."""

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

WORKLOG_TARGETS = ('jira', 'tempo', 'none')


def _bool(value, default):
    if value is None or str(value).strip() == '':
        return default
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def _minutes(value, default):
    """Turn '7', '7:30' or '07:00' into minutes after midnight."""
    if value is None or str(value).strip() == '':
        value = default
    text = str(value).strip()
    hours, _, minutes = text.partition(':')
    try:
        total = int(hours) * 60 + (int(minutes) if minutes else 0)
    except ValueError:
        raise ValueError(f"'{text}' is not a valid time. Use 7 or 7:30.")
    if not 0 <= total <= 24 * 60:
        raise ValueError(f"'{text}' is not a valid time of day.")
    return total


def _site(value):
    """Reduce a Jira address to scheme and host.

    The REST path is added by the Jira client, so anything after the host
    (a trailing slash, /jira/projects, /rest/api/3 ...) is dropped here.
    """
    text = (value or '').strip()
    if not text:
        return ''
    if '://' not in text:
        text = 'https://' + text
    parts = urlsplit(text)
    return f'{parts.scheme}://{parts.netloc}'


@dataclass
class Config:
    HOST: str = '127.0.0.1'
    PORT: int = 3000
    DEBUG: bool = False

    JIRA_INSTANCE_URL: str = ''
    JIRA_USERNAME: str = ''
    JIRA_API_TOKEN: str = ''
    JIRA_CLOUD_ID: str = ''          # optional, only used for tokens with scopes
    JIRA_GATEWAY_URL: str = 'https://api.atlassian.com'

    USE_MOCK_DATA: bool = True
    WORKLOG_TARGET: str = 'jira'

    TEMPO_API_BASE_URL: str = 'https://api.tempo.io/4'
    TEMPO_API_TOKEN: str = ''

    TIMEZONE: str = 'Africa/Johannesburg'
    WORK_START: int = 7 * 60
    WORK_END: int = 18 * 60
    LUNCH_START: int = 12 * 60
    LUNCH_END: int = 13 * 60

    DATABASE_PATH: str = os.path.join(BASE_DIR, 'database.db')
    DATA_DIR: str = os.path.join(BASE_DIR, 'data')

    @classmethod
    def from_env(cls, env=None):
        if env is None:
            load_dotenv(os.path.join(BASE_DIR, '.env'))
            env = os.environ
        get = env.get
        return cls(
            HOST=(get('HOST') or '127.0.0.1').strip(),
            PORT=int(get('PORT') or 3000),
            DEBUG=_bool(get('DEBUG'), False),
            JIRA_INSTANCE_URL=_site(get('JIRA_INSTANCE_URL')),
            JIRA_USERNAME=(get('JIRA_USERNAME') or '').strip(),
            JIRA_API_TOKEN=(get('JIRA_API_TOKEN') or '').strip(),
            JIRA_CLOUD_ID=(get('JIRA_CLOUD_ID') or '').strip(),
            USE_MOCK_DATA=_bool(get('USE_MOCK_DATA'), True),
            WORKLOG_TARGET=(get('WORKLOG_TARGET') or 'jira').strip().lower(),
            TEMPO_API_BASE_URL=(get('TEMPO_API_BASE_URL')
                                or 'https://api.tempo.io/4').strip().rstrip('/'),
            TEMPO_API_TOKEN=(get('TEMPO_API_TOKEN') or '').strip(),
            TIMEZONE=(get('TIMEZONE') or 'Africa/Johannesburg').strip(),
            WORK_START=_minutes(get('WORKING_HOURS_START'), '7:00'),
            WORK_END=_minutes(get('WORKING_HOURS_END'), '18:00'),
            LUNCH_START=_minutes(get('LUNCH_START'), '12:00'),
            LUNCH_END=_minutes(get('LUNCH_END'), '13:00'),
            DATABASE_PATH=get('DATABASE_PATH') or os.path.join(BASE_DIR, 'database.db'),
        )

    @property
    def needs_jira(self):
        """Jira is used for live lists, and for both real worklog targets."""
        return (not self.USE_MOCK_DATA) or self.WORKLOG_TARGET in ('jira', 'tempo')

    def validate(self):
        problems = []

        if self.WORKLOG_TARGET not in WORKLOG_TARGETS:
            problems.append(
                f"WORKLOG_TARGET must be one of {', '.join(WORKLOG_TARGETS)} "
                f"(got '{self.WORKLOG_TARGET}')")

        if self.needs_jira:
            for key in ('JIRA_INSTANCE_URL', 'JIRA_USERNAME', 'JIRA_API_TOKEN'):
                if not getattr(self, key):
                    problems.append(f'{key} is not set')
            if self.JIRA_INSTANCE_URL and not self.JIRA_INSTANCE_URL.startswith('https://'):
                problems.append('JIRA_INSTANCE_URL must start with https://')

        if self.WORKLOG_TARGET == 'tempo' and not self.TEMPO_API_TOKEN:
            problems.append('TEMPO_API_TOKEN is not set (needed for WORKLOG_TARGET=tempo)')

        if not self.WORK_START < self.WORK_END:
            problems.append('WORKING_HOURS_START must be before WORKING_HOURS_END')
        if not self.LUNCH_START <= self.LUNCH_END:
            problems.append('LUNCH_START must not be after LUNCH_END')

        if problems:
            raise ValueError(
                'Configuration problems in .env:\n'
                + '\n'.join(f'  - {p}' for p in problems)
                + '\nSee .env.example for the expected values.')
        return self
