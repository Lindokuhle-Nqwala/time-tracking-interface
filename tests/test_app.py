"""End-to-end tests: the real application against a local stand-in for Jira/Tempo.

Run:  python -m unittest discover tests
"""

import os
import tempfile
import unittest

from config import Config, _minutes, _site
from migrations import migrate
from server import create_app
from tests.fake_services import CLOUD_ID, EMAIL, TEMPO_TOKEN, TOKEN, FakeServices

DATE = '2026-11-17'  # a Tuesday


class AppTestCase(unittest.TestCase):
    target = 'jira'
    use_mock_data = False
    token = TOKEN

    def setUp(self):
        self.fake = FakeServices().start()
        self.addCleanup(self.fake.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(
            JIRA_INSTANCE_URL=self.fake.url, JIRA_USERNAME=EMAIL, JIRA_API_TOKEN=self.token,
            USE_MOCK_DATA=self.use_mock_data, WORKLOG_TARGET=self.target,
            TEMPO_API_BASE_URL=self.fake.url + '/4', TEMPO_API_TOKEN=TEMPO_TOKEN,
            JIRA_GATEWAY_URL=self.fake.url,
            DATABASE_PATH=os.path.join(folder.name, 'test.db'))
        self.client = create_app(self.cfg).test_client()

    def log(self, code='ICT-290', hours=2, minutes=0, project='ICT-82', notes='', date=DATE):
        return self.client.post('/api/time-entries', json={
            'projectKey': project, 'code': code, 'date': date,
            'hours': hours, 'minutes': minutes, 'notes': notes})

    def times(self, response):
        return [f"{s['start']}-{s['end']}" for s in response.get_json()['entry']['segments']]


class JiraTargetTests(AppTestCase):
    def test_status_shows_the_account_the_token_belongs_to(self):
        status = self.client.get('/api/status').get_json()
        self.assertEqual(status['user'], 'Test User')
        self.assertEqual(status['worklogTarget'], 'jira')

    def test_projects_are_the_top_of_the_hierarchy_grouped_under_their_space(self):
        data = self.client.get('/api/projects').get_json()
        self.assertEqual(data['source'], 'jira')
        real = [(p['space'], p['key']) for p in data['projects'] if not p.get('other')]
        # ICC-39 is an epic with no initiative above it, so it is a project too.
        self.assertEqual(real, [('ICC', 'ICC-39'), ('ICC', 'ICC-95'), ('ICT', 'ICT-82')])
        self.assertEqual({p['spaceName'] for p in data['projects'] if p['space'] == 'ICT'},
                         {'ACME: Creatio Team'})
        # Every space also offers "other work" under its own key.
        self.assertEqual({p['key'] for p in data['projects'] if p.get('other')},
                         {'ICT', 'INT', 'ICC'})
        # Tasks and subtasks are never offered as projects.
        keys = [p['key'] for p in data['projects']]
        for task in ('ICT-290', 'ICT-293', 'ICC-52', 'ICT-71'):
            self.assertNotIn(task, keys)
        self.assertIn(('GET', '/rest/api/3/project/search'), self.fake.requests)

    def test_codes_are_everything_beneath_the_chosen_project(self):
        data = self.client.get('/api/projects/ICT-82/codes').get_json()
        self.assertEqual([(c['code'], c['depth']) for c in data['codes']], [
            ('ICT-290', 0), ('ICT-293', 1), ('ICT-292', 1), ('ICT-291', 1),
            ('ICT-87', 0), ('ICT-92', 1), ('ICT-94', 2)])
        icc = self.client.get('/api/projects/ICC-95/codes').get_json()['codes']
        self.assertEqual([(c['code'], c['depth']) for c in icc], [
            ('ICC-52', 0), ('ICC-79', 1), ('ICC-51', 0), ('ICC-80', 1), ('ICC-81', 1)])

    def test_codes_of_one_project_do_not_include_another_projects_work(self):
        codes = [c['code'] for c in
                 self.client.get('/api/projects/ICC-95/codes').get_json()['codes']]
        self.assertFalse({'ICT-290', 'ICT-71', 'INT-4'} & set(codes))

    def test_other_work_lists_items_that_are_not_under_a_project(self):
        data = self.client.get('/api/projects/ICT/codes').get_json()
        self.assertEqual([(c['code'], c['group']) for c in data['codes']],
                         [('ICT-71', 'training')])
        data = self.client.get('/api/projects/INT/codes').get_json()
        self.assertEqual([(c['code'], c['group']) for c in data['codes']],
                         [('INT-4', 'meetings')])

    def test_a_project_with_nothing_beneath_it_is_logged_on_directly(self):
        data = self.client.get('/api/projects/ICC-39/codes').get_json()
        self.assertEqual([c['code'] for c in data['codes']], ['ICC-39'])
        self.assertEqual(self.log(code='ICC-39', project='ICC-39').status_code, 201)

    def test_order_falls_back_to_key_when_jira_has_no_rank_field(self):
        self.fake.no_rank = True
        codes = self.client.get('/api/projects/ICC-95/codes').get_json()['codes']
        self.assertEqual([c['code'] for c in codes],
                         ['ICC-51', 'ICC-80', 'ICC-81', 'ICC-52', 'ICC-79'])

    def test_issue_types_without_hierarchy_levels_are_recognised_by_name(self):
        self.fake.no_hierarchy = True
        data = self.client.get('/api/projects').get_json()
        self.assertIn('ICT-82', [p['key'] for p in data['projects']])

    def test_logging_on_a_deep_task_goes_to_that_issue(self):
        self.assertEqual(self.log(code='ICT-94').status_code, 201)
        self.assertIn(('POST', '/rest/api/3/issue/ICT-94/worklog'), self.fake.requests)
        entry = self.client.get(f'/api/time-entries?date={DATE}').get_json()['entries'][0]
        self.assertEqual((entry['projectKey'], entry['code']), ('ICT-82', 'ICT-94'))

    def test_entry_is_posted_to_the_jira_worklog_address(self):
        response = self.log(notes='Built the setup page')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()['entry']['status'], 'synced')
        self.assertIn(('POST', '/rest/api/3/issue/ICT-290/worklog'), self.fake.requests)

        saved = self.fake.worklogs[0]
        self.assertEqual(saved['started'], '2026-11-17T07:00:00.000+0200')
        self.assertEqual(saved['timeSpentSeconds'], 7200)
        self.assertEqual(saved['comment']['type'], 'doc')
        self.assertEqual(saved['comment']['content'][0]['content'][0]['text'],
                         'Built the setup page')

    def test_empty_notes_send_no_comment(self):
        self.log()
        self.assertIsNone(self.fake.worklogs[0]['comment'])

    def test_five_two_hour_entries_line_up_and_the_sixth_is_refused(self):
        placed = [self.times(self.log()) for _ in range(5)]
        self.assertEqual(placed, [
            ['07:00-09:00'], ['09:00-11:00'], ['11:00-12:00', '13:00-14:00'],
            ['14:00-16:00'], ['16:00-18:00']])
        self.assertEqual(sorted(w['started'][11:16] for w in self.fake.worklogs),
                         ['07:00', '09:00', '11:00', '13:00', '14:00', '16:00'])
        self.assertEqual(sum(w['timeSpentSeconds'] for w in self.fake.worklogs), 10 * 3600)

        sixth = self.log(hours=0, minutes=30)
        self.assertEqual(sixth.status_code, 400)
        self.assertIn('Not enough free time', sixth.get_json()['error'])
        self.assertEqual(len(self.fake.worklogs), 6)

    def test_time_already_in_jira_is_not_overlapped(self):
        # Logged outside this app, e.g. by the bulk worklog script.
        self.fake.add_worklog('INT-4', '2026-11-17T07:00:00.000+0200', 3600)
        self.assertEqual(self.times(self.log()), ['08:00-10:00'])

        day = self.client.get(f'/api/time-entries?date={DATE}').get_json()
        self.assertEqual(day['others'][0]['code'], 'INT-4')
        self.assertEqual(day['others'][0]['start'], '07:00')
        self.assertEqual(day['loggedMinutes'], 180)
        self.assertEqual(day['freeMinutes'], 420)

    def test_another_persons_worklog_on_the_same_issue_is_ignored(self):
        self.fake.add_worklog('ICT-290', '2026-11-17T07:00:00.000+0200', 3600,
                              account_id='someone-else')
        self.assertEqual(self.times(self.log()), ['07:00-09:00'])

    def test_worklogs_from_other_days_are_ignored(self):
        self.fake.add_worklog('INT-4', '2026-11-16T07:00:00.000+0200', 3600)
        self.assertEqual(self.times(self.log()), ['07:00-09:00'])

    def test_failed_send_is_kept_and_can_be_sent_again_once(self):
        self.fake.fail_posts = 1
        entry = self.log().get_json()['entry']
        self.assertEqual(entry['status'], 'failed')
        self.assertIn('503', entry['segments'][0]['error'])
        self.assertEqual(len(self.fake.worklogs), 0)

        retried = self.client.post(f"/api/time-entries/{entry['id']}/retry").get_json()['entry']
        self.assertEqual(retried['status'], 'synced')
        self.assertEqual(len(self.fake.worklogs), 1)

        # Sending again when nothing is waiting must not create a second worklog.
        self.client.post(f"/api/time-entries/{entry['id']}/retry")
        self.assertEqual(len(self.fake.worklogs), 1)

    def test_retry_does_not_duplicate_a_worklog_that_did_arrive(self):
        self.fake.lose_responses = 1   # Jira saves it, but the answer is lost
        entry = self.log().get_json()['entry']
        self.assertEqual(entry['status'], 'failed')
        self.assertEqual(len(self.fake.worklogs), 1)

        retried = self.client.post(f"/api/time-entries/{entry['id']}/retry").get_json()['entry']
        self.assertEqual(retried['status'], 'synced')
        self.assertEqual(retried['segments'][0]['externalId'], self.fake.worklogs[0]['id'])
        self.assertEqual(len(self.fake.worklogs), 1)

    def test_failed_entry_still_holds_its_place_in_the_day(self):
        self.fake.fail_posts = 1
        self.log()
        self.assertEqual(self.times(self.log()), ['09:00-11:00'])

    def test_code_from_the_wrong_project_is_rejected(self):
        response = self.log(code='ICC-52', project='ICT-82')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.fake.worklogs), 0)

    def test_bad_input_is_rejected_before_anything_is_sent(self):
        for body in (
            {'projectKey': 'ICT-82', 'code': 'ICT-290', 'date': DATE, 'hours': 0, 'minutes': 0},
            {'projectKey': 'ICT-82', 'code': 'ICT-290', 'date': DATE, 'hours': 1, 'minutes': 75},
            {'projectKey': 'ICT-82', 'code': 'ICT-290', 'date': '17/11/2026', 'hours': 1},
            {'projectKey': 'ICT-82', 'code': 'ICT-290/../x', 'date': DATE, 'hours': 1},
            {'projectKey': 'ICT-82', 'code': 'ICT-290', 'date': DATE, 'hours': 'two'},
            {'projectKey': 'ICT-82', 'code': 'ICT-290', 'date': DATE, 'hours': 1, 'notes': 'x' * 501},
            {'projectKey': 'ict 82', 'code': 'ICT-290', 'date': DATE, 'hours': 1},
            {},
        ):
            self.assertEqual(self.client.post('/api/time-entries', json=body).status_code, 400)
        self.assertEqual(len(self.fake.worklogs), 0)

    def test_report_totals_by_project(self):
        self.log()
        self.log(code='INT-4', project='INT', hours=1)
        report = self.client.get(f'/api/reports/summary?from={DATE}&to={DATE}').get_json()
        self.assertEqual({p['project_key']: p['minutes'] for p in report['byProject']},
                         {'ICT-82': 120, 'INT': 60})

    def test_health_check_reports_connected(self):
        response = self.client.get('/health/api')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['jira'], 'connected')

    def test_the_old_projects_address_does_not_exist(self):
        """/rest/api/3/projects (plural) is what returned 404 before."""
        import requests
        old = requests.get(self.fake.url + '/rest/api/3/projects', auth=(EMAIL, TOKEN))
        new = requests.get(self.fake.url + '/rest/api/3/project/search', auth=(EMAIL, TOKEN))
        self.assertEqual((old.status_code, new.status_code), (404, 200))


class ChangedOutsideTheAppTests(AppTestCase):
    """Worklogs deleted or edited directly in Jira/Tempo after this app sent them."""

    def day(self):
        return self.client.get(f'/api/time-entries?date={DATE}').get_json()

    def test_entry_deleted_in_jira_disappears_and_frees_its_time(self):
        self.log()
        self.log(code='ICT-291')
        self.fake.worklogs.pop(0)                      # 07:00-09:00 deleted in Tempo/Jira

        day = self.day()
        self.assertEqual([e['code'] for e in day['entries']], ['ICT-291'])
        self.assertEqual((day['loggedMinutes'], day['freeMinutes']), (120, 480))
        self.assertEqual(self.times(self.log(hours=1)), ['07:00-08:00'])

    def test_deletion_is_noticed_when_logging_without_opening_the_day_first(self):
        self.log()
        self.fake.worklogs.clear()
        self.assertEqual(self.times(self.log()), ['07:00-09:00'])

    def test_one_block_of_a_split_entry_deleted(self):
        self.log(hours=6)                              # 07:00-12:00 + 13:00-14:00
        self.fake.worklogs.pop(1)                      # afternoon block deleted
        entry = self.day()['entries'][0]
        self.assertEqual([(s['start'], s['end']) for s in entry['segments']], [('07:00', '12:00')])
        self.assertEqual(entry['durationMinutes'], 300)

    def test_entry_moved_and_shortened_in_jira_is_followed(self):
        self.log()
        self.fake.worklogs[0].update(started='2026-11-17T10:00:00.000+0200', timeSpentSeconds=3600)
        entry = self.day()['entries'][0]
        self.assertEqual((entry['segments'][0]['start'], entry['segments'][0]['end']),
                         ('10:00', '11:00'))
        self.assertEqual(entry['duration'], '1h')
        self.assertEqual(self.times(self.log(hours=4)), ['07:00-10:00', '11:00-12:00'])

    def test_entry_moved_to_another_day_leaves_this_day(self):
        self.log()
        self.fake.worklogs[0]['started'] = '2026-11-18T07:00:00.000+0200'
        self.assertEqual(self.day()['entries'], [])
        other = self.client.get('/api/time-entries?date=2026-11-18').get_json()
        self.assertEqual(other['others'][0]['code'], 'ICT-290')

    def test_nothing_is_removed_when_jira_cannot_be_checked(self):
        self.log()
        self.fake.fail_reads = True
        day = self.day()
        self.assertEqual(len(day['entries']), 1)
        self.assertIn('Could not check', day['warning'])

    def test_entry_that_was_never_sent_is_left_alone(self):
        self.fake.fail_posts = 1
        self.log()
        self.assertEqual(self.day()['entries'][0]['status'], 'failed')


WEEK = ['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20']  # Mon-Fri


class PeriodTests(AppTestCase):
    """Logging the same time on every chosen day of a week or a month."""

    def log_days(self, dates, hours=8, minutes=0, code='ICT-290', project='ICT-82', notes=''):
        return self.client.post('/api/time-entries/bulk', json={
            'projectKey': project, 'code': code, 'dates': dates,
            'hours': hours, 'minutes': minutes, 'notes': notes})

    def test_a_week_is_logged_one_entry_per_day(self):
        response = self.log_days(WEEK, notes='Sprint work')
        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        self.assertEqual((data['days'], data['totalMinutes'], data['total']), (5, 2400, '40h'))
        self.assertEqual([e['date'] for e in data['entries']], WEEK)
        self.assertEqual({e['status'] for e in data['entries']}, {'synced'})
        # 8h around lunch: 07:00-12:00 and 13:00-16:00 on each day.
        self.assertEqual(len(self.fake.worklogs), 10)
        self.assertEqual(sorted({w['started'][:10] for w in self.fake.worklogs}), WEEK)
        self.assertEqual(sum(w['timeSpentSeconds'] for w in self.fake.worklogs), 40 * 3600)

    def test_each_day_is_arranged_around_what_is_already_there(self):
        self.fake.add_worklog('INT-4', '2026-11-18T07:00:00.000+0200', 3600)
        self.log_days(WEEK, hours=2)
        wednesday = self.client.get('/api/time-entries?date=2026-11-18').get_json()
        self.assertEqual([(s['start'], s['end']) for s in wednesday['entries'][0]['segments']],
                         [('08:00', '10:00')])

    def test_nothing_is_logged_if_one_day_is_too_full(self):
        self.log(hours=8, date='2026-11-19')
        sent = len(self.fake.worklogs)
        response = self.log_days(WEEK, hours=4)
        self.assertEqual(response.status_code, 400)
        body = response.get_json()
        self.assertEqual(body['fullDays'], [
            {'date': '2026-11-19', 'freeMinutes': 120, 'free': '2h'}])
        self.assertIn('Nothing was logged', body['error'])
        self.assertEqual(len(self.fake.worklogs), sent)
        self.assertEqual(self.client.get('/api/time-entries?date=2026-11-16')
                         .get_json()['entries'], [])

    def test_a_month_of_weekdays(self):
        november = [f'2026-11-{d:02d}' for d in range(1, 31)]
        weekdays = [d for d in november
                    if __import__('datetime').date.fromisoformat(d).isoweekday() <= 5]
        data = self.log_days(weekdays, hours=1).get_json()
        self.assertEqual(data['days'], 21)
        self.assertEqual(len(self.fake.worklogs), 21)

    def test_bad_day_lists_are_rejected(self):
        for dates in ([], None, '2026-11-16', ['16/11/2026'],
                      [f'2026-10-{d:02d}' for d in range(1, 32)] + ['2026-11-01'],
                      ['2026-11-01', '2026-12-15']):
            self.assertEqual(self.log_days(dates).status_code, 400, dates)
        self.assertEqual(len(self.fake.worklogs), 0)

    def test_repeated_days_are_logged_once(self):
        data = self.log_days(['2026-11-16', '2026-11-16'], hours=1).get_json()
        self.assertEqual(data['days'], 1)

    def test_overview_shows_logged_and_free_time_per_day(self):
        self.fake.add_worklog('INT-4', '2026-11-17T07:00:00.000+0200', 3600)
        self.log(hours=2, date='2026-11-16')
        data = self.client.get('/api/time-entries/days?from=2026-11-16&to=2026-11-22').get_json()
        self.assertEqual(len(data['days']), 7)
        self.assertEqual([(d['date'], d['weekday'], d['loggedMinutes'], d['freeMinutes'])
                          for d in data['days'][:3]],
                         [('2026-11-16', 1, 120, 480), ('2026-11-17', 2, 60, 540),
                          ('2026-11-18', 3, 0, 600)])
        self.assertEqual(data['days'][-1]['weekday'], 7)
        self.assertEqual(data['logged'], '3h')

    def test_overview_range_is_checked(self):
        for query in ('from=2026-11-22&to=2026-11-16', 'from=2026-01-01&to=2026-03-01',
                      'from=2026-11-16'):
            self.assertEqual(self.client.get(f'/api/time-entries/days?{query}').status_code, 400)


    def test_overview_includes_each_days_blocks_for_the_calendar(self):
        self.fake.add_worklog('INT-4', '2026-11-17T07:00:00.000+0200', 3600)
        self.log(hours=6, date='2026-11-16')
        days = self.client.get('/api/time-entries/days?from=2026-11-16&to=2026-11-17') \
            .get_json()['days']
        monday, tuesday = days
        self.assertEqual([(s['start'], s['end']) for s in monday['entries'][0]['segments']],
                         [('07:00', '12:00'), ('13:00', '14:00')])
        self.assertEqual([(o['code'], o['start'], o['end']) for o in tuesday['others']],
                         [('INT-4', '07:00', '08:00')])


class FavouriteTests(AppTestCase):
    def favourite(self, method, code, project='ICT-82'):
        return getattr(self.client, method)('/api/favourites',
                                            json={'projectKey': project, 'code': code})

    def test_codes_can_be_starred_and_unstarred(self):
        self.assertEqual(self.client.get('/api/favourites').get_json()['favourites'], [])
        self.favourite('post', 'ICT-94')
        data = self.favourite('post', 'INT-4', project='INT').get_json()
        self.assertEqual([(f['projectKey'], f['code'], f['codeName']) for f in data['favourites']],
                         [('ICT-82', 'ICT-94', 'Contact form fields'),
                          ('INT', 'INT-4', 'Internal Meeting')])
        self.favourite('post', 'ICT-94')            # starring twice keeps one
        data = self.favourite('delete', 'ICT-94').get_json()
        self.assertEqual([f['code'] for f in data['favourites']], ['INT-4'])
        self.assertEqual([f['code'] for f in
                          self.client.get('/api/favourites').get_json()['favourites']], ['INT-4'])

    def test_only_real_codes_of_the_project_can_be_starred(self):
        self.assertEqual(self.favourite('post', 'ICC-52').status_code, 400)
        self.assertEqual(self.favourite('post', 'nope').status_code, 400)
        self.assertEqual(self.client.get('/api/favourites').get_json()['favourites'], [])


class LocalOnlyPeriodTests(PeriodTests):
    target = 'none'
    use_mock_data = True

    def test_a_week_is_logged_one_entry_per_day(self):
        data = self.log_days(WEEK).get_json()
        self.assertEqual({e['status'] for e in data['entries']}, {'local'})
        self.assertEqual(self.fake.requests, [])

    # These rely on worklogs that exist only in Jira.
    test_each_day_is_arranged_around_what_is_already_there = None
    test_overview_shows_logged_and_free_time_per_day = None
    test_a_month_of_weekdays = None
    test_nothing_is_logged_if_one_day_is_too_full = None
    test_overview_includes_each_days_blocks_for_the_calendar = None


class TempoPeriodTests(AppTestCase):
    target = 'tempo'

    def test_a_week_goes_to_tempo(self):
        response = self.client.post('/api/time-entries/bulk', json={
            'projectKey': 'ICT-82', 'code': 'ICT-290', 'dates': WEEK, 'hours': 2})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(sorted(w['startDate'] for w in self.fake.tempo_worklogs), WEEK)


class ScopedTokenTests(AppTestCase):
    """A token created "with scopes" is refused on the site address."""

    def setUp(self):
        super().setUp()
        self.fake.scoped_token = True

    def test_app_switches_to_the_gateway_address_by_itself(self):
        health = self.client.get('/health/api')
        self.assertEqual(health.status_code, 200)
        self.assertIn(f'/ex/jira/{CLOUD_ID}/rest/api/3', health.get_json()['jiraAddress'])

        self.assertEqual(self.client.get('/api/projects').get_json()['source'], 'jira')
        self.assertEqual(self.log().get_json()['entry']['status'], 'synced')
        self.assertEqual(self.fake.worklogs[0]['started'], '2026-11-17T07:00:00.000+0200')
        self.assertEqual(self.times(self.log()), ['09:00-11:00'])

    def test_site_address_is_only_tried_once(self):
        self.client.get('/health/api')
        self.log()
        site_calls = [p for _, p in self.fake.requests if p.startswith('/rest/api/3/')]
        self.assertEqual(site_calls, ['/rest/api/3/myself'])

    def test_missing_scope_is_named_in_the_error(self):
        self.fake.scopes = {'read:jira-work', 'write:jira-work'}   # as created earlier
        health = self.client.get('/health/api')
        self.assertEqual(health.status_code, 502)
        self.assertIn('read:jira-user', health.get_json()['jira'])


class WrongTokenTests(AppTestCase):
    token = 'wrong-token'

    def test_health_check_explains_a_rejected_login(self):
        response = self.client.get('/health/api')
        self.assertEqual(response.status_code, 502)
        self.assertIn('JIRA_API_TOKEN', response.get_json()['jira'])

    def test_projects_fall_back_to_the_saved_list_with_a_warning(self):
        data = self.client.get('/api/projects').get_json()
        self.assertEqual(data['source'], 'file')
        self.assertEqual(len(data['projects']), 16)
        self.assertIn('401', data['warning'])

    def test_logging_time_reports_the_login_problem(self):
        response = self.log()
        self.assertEqual(response.status_code, 502)
        self.assertIn('401', response.get_json()['error'])


class LocalOnlyTests(AppTestCase):
    target = 'none'
    use_mock_data = True

    def test_nothing_is_sent_anywhere(self):
        self.assertEqual(self.client.get('/api/projects').get_json()['source'], 'file')
        codes = self.client.get('/api/projects/ICC-95/codes').get_json()['codes']
        self.assertEqual([c['code'] for c in codes], ['ICC-52', 'ICC-51'])

        first = self.log(code='ICC-52', project='ICC-95')
        self.assertEqual(first.get_json()['entry']['status'], 'local')
        self.assertEqual(self.times(self.log(code='ICC-51', project='ICC-95')), ['09:00-11:00'])
        self.assertEqual(self.fake.requests, [])

    def test_saved_lists_have_the_same_shape_as_jira(self):
        projects = self.client.get('/api/projects').get_json()['projects']
        self.assertEqual({p['key'] for p in projects if not p.get('other')},
                         {'ICT-82', 'ICC-95'})
        nested = self.client.get('/api/projects/ICT-82/codes').get_json()['codes']
        self.assertEqual([(c['code'], c['depth']) for c in nested][:4],
                         [('ICT-290', 0), ('ICT-293', 1), ('ICT-292', 1), ('ICT-291', 1)])
        other = self.client.get('/api/projects/INT/codes').get_json()['codes']
        self.assertEqual((other[0]['code'], other[0]['group']), ('INT-4', 'meetings'))
        self.assertEqual(self.log(code='INT-4', project='INT').status_code, 201)

    def test_database_setup_script_loads_the_data_files(self):
        self.assertEqual(migrate(self.cfg), (16, 23))
        self.assertEqual(migrate(self.cfg), (16, 23))  # safe to run twice


class MockListsWithJiraTargetTests(AppTestCase):
    """The .env.example default: lists from data/, time sent to Jira."""
    use_mock_data = True

    def test_lists_come_from_files_and_time_goes_to_jira(self):
        self.assertEqual(self.client.get('/api/projects').get_json()['source'], 'file')
        self.assertEqual(self.log().get_json()['entry']['status'], 'synced')
        self.assertEqual(len(self.fake.worklogs), 1)


class TempoTargetTests(AppTestCase):
    target = 'tempo'

    def test_entry_is_posted_to_tempo_with_issue_id_and_account_id(self):
        entry = self.log(hours=6, notes='Workshop').get_json()['entry']
        self.assertEqual(entry['status'], 'synced')
        self.assertEqual(self.fake.worklogs, [])
        first, second = self.fake.tempo_worklogs
        self.assertEqual(first['issueId'], 20290)
        self.assertEqual((first['startDate'], first['startTime'], first['timeSpentSeconds']),
                         (DATE, '07:00:00', 5 * 3600))
        self.assertEqual((second['startTime'], second['timeSpentSeconds']), ('13:00:00', 3600))
        self.assertEqual(first['description'], 'Workshop')

    def test_time_already_in_tempo_is_not_overlapped(self):
        self.log()
        self.assertEqual(self.times(self.log()), ['09:00-11:00'])

    def test_entry_deleted_in_tempo_disappears(self):
        self.log()
        self.fake.tempo_worklogs.clear()
        day = self.client.get(f'/api/time-entries?date={DATE}').get_json()
        self.assertEqual((day['entries'], day['freeMinutes']), ([], 600))


class ConfigTests(unittest.TestCase):
    def test_site_keeps_only_scheme_and_host(self):
        for given in ('https://example-company.atlassian.net',
                      'https://example-company.atlassian.net/',
                      'https://example-company.atlassian.net/jira/projects',
                      'https://example-company.atlassian.net/rest/api/3',
                      'example-company.atlassian.net'):
            self.assertEqual(_site(given), 'https://example-company.atlassian.net')

    def test_times_accept_hours_or_hours_and_minutes(self):
        self.assertEqual((_minutes('7', '0'), _minutes('07:30', '0'), _minutes(None, '18:00')),
                         (420, 450, 1080))

    def test_missing_jira_settings_are_listed(self):
        with self.assertRaises(ValueError) as raised:
            Config.from_env({'WORKLOG_TARGET': 'jira'}).validate()
        for key in ('JIRA_INSTANCE_URL', 'JIRA_USERNAME', 'JIRA_API_TOKEN'):
            self.assertIn(key, str(raised.exception))

    def test_local_only_mode_needs_no_credentials(self):
        Config.from_env({'WORKLOG_TARGET': 'none', 'USE_MOCK_DATA': 'True'}).validate()

    def test_old_env_files_still_load(self):
        cfg = Config.from_env({
            'JIRA_INSTANCE_URL': 'https://example-company.atlassian.net/',
            'JIRA_USERNAME': 'a@b.c', 'JIRA_API_TOKEN': 't', 'JIRA_CLOUD_ID': 'ignored',
            'TEMPO_INSTANCE_URL': 'https://ignored', 'WORKING_HOURS_START': '7',
            'WORKING_HOURS_END': '18', 'LUNCH_START': '12', 'LUNCH_END': '13'}).validate()
        self.assertEqual((cfg.WORK_START, cfg.WORK_END), (420, 1080))


if __name__ == '__main__':
    unittest.main()
