# Copyright 2019 LiveSite authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import argparse
import logging
import re
from typing import Any

import bs4
import requests

from livecli.scrapers import base

_DEFAULT_COLORS = (
    '#F44336',  # red
    '#4CAF50',  # green
    '#EAD61E',  # yellow
    '#3F51B5',  # blue
    '#F48FB1',  # pink
    '#FF9800',  # orange
    '#81D4FA',  # cyan
    '#E040FB',  # purple
    '#76FF03',  # light green
    '#FFFFFF',  # white
    '#000000',  # black
)

_LABEL_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'

TEAM_ID_FORMATS = {
    'colon-prefix': '"ID: Name" (e.g. "01: TeamA")',
    'team-prefix': '"teamID" (e.g. "team01")',
}


def parse_colon_prefix_id(text: str) -> str | None:
    try:
        return str(int(text.split(':', 1)[0], 10))
    except ValueError:
        return None


def parse_team_prefix_id(text: str) -> str | None:
    m = re.match(r'^team(\d+)', text, re.IGNORECASE)
    return str(int(m.group(1), 10)) if m else None


def _is_team_row(row: bs4.element.Tag) -> bool:
    # DOMjudge 9+ marks team rows with data-team-id, older versions with id="team:N".
    return 'data-team-id' in row.attrs or row.attrs.get('id', '').startswith('team:')


class DomjudgeScraper(base.Scraper):
    def __init__(self, options: argparse.Namespace):
        self._options = options

    def has_credentials(self) -> bool:
        """Check if login credentials are configured."""
        return (hasattr(self._options, 'login_user') and
                self._options.login_user is not None and
                self._options.login_user != '')

    def scrape_impl(self, resources: dict[str, bytes]) -> dict[str, Any]:
        html = resources['standings'].decode('utf-8')
        doc = bs4.BeautifulSoup(html, 'html5lib')

        if doc.select('#loginform'):
            raise base.NeedLoginException()

        standings = {'problems': [], 'entries': []}

        scoreheader_elems = doc.select('.scoreheader')
        if not scoreheader_elems:
            raise Exception('Scoreboard not available yet')
        scoreheader_elem = scoreheader_elems[0]
        for index_problem, problem_elem in enumerate(scoreheader_elem.select('th')[3:]):
            # label = problem_elem.get_text().strip()
            label = _LABEL_CHARS[index_problem % len(_LABEL_CHARS)]
            tooltip = problem_elem.attrs.get('title', '')
            if tooltip.startswith('problem '):
                name = tooltip[len('problem '):].strip(' \'')
            else:
                name = ''
            circles = problem_elem.select('.problem-badge')
            if circles:
                style = circles[0].attrs.get('style', '')
                m = re.search(r'background-color:\s*([^\s;]+)\s*;', style)
                color = m.group(1) if m else ''
            else:
                color = _DEFAULT_COLORS[index_problem % len(_DEFAULT_COLORS)]
            standings['problems'].append({
                'label': label,
                # 'name': name,
                'name': label,
                'color': color,
            })

        scoreboard_elem = doc.select('table.scoreboard')[0]
        last_rank = 1
        for team_elem in scoreboard_elem.select('tbody tr'):
            if not _is_team_row(team_elem):
                # Teams are grouped by category sort order, each group followed by a
                # summary row. Only the first group is scraped.
                break
            team_problems = []
            for problem_elem in team_elem.select('td.score_cell'):
                text = problem_elem.get_text().strip()
                if not text:
                    penalty, attempts, pendings = 0, 0, 0
                else:
                    m = re.search(r'^(?:(?P<penalty>\d+)\s+)?(?P<attempts>\d+)\s+(?:\+\s+(?P<pendings>\d+)\s+)?(?:try|tries)$', text)
                    assert m, text
                    penalty = int(m.group('penalty') or '0')
                    attempts = int(m.group('attempts'))
                    pendings = int(m.group('pendings') or '0')
                solved = len(problem_elem.select('.score_correct')) > 0
                isFirst = len(problem_elem.select('.score_first')) > 0
                problem = {
                    'attempts': attempts,
                    'pendings': pendings,
                    'penalty': penalty,
                    'solved': solved,
                }
                if self._options.extract_first_ac:
                    problem['isFirst'] = isFirst
                team_problems.append(problem)
            rank = team_elem.select('.scorepl')[0].get_text().strip()
            if rank:
                last_rank = rank = int(rank)
            else:
                rank = last_rank
            name = team_elem.select('.scoretn .forceWidth')[0].get_text().strip()
            # Strip badge texts
            for badge in team_elem.select('.badge'):
                prefix = badge.get_text().strip()
                assert name.startswith(prefix)
                name = name[len(prefix):].strip()
            format_type = self._options.team_id_format
            if format_type == 'team-prefix':
                id_source = team_elem.attrs.get('data-team-external-id')
                if id_source is None:
                    raise Exception(
                        '--team-id-format=team-prefix reads the team external ID, '
                        'which the scoreboard HTML only has since DOMjudge 9')
                tid = parse_team_prefix_id(id_source)
            else:
                id_source = name
                tid = parse_colon_prefix_id(id_source)
            if tid is None:
                logging.warning('Skipping team "%s" - "%s" does not match %s format',
                                name, id_source, TEAM_ID_FORMATS[format_type])
                continue
            solved = int(team_elem.select('.scorenc')[0].get_text().strip())
            penalty = int(team_elem.select('.scorett')[0].get_text().strip())
            standings['entries'].append({
                'teamId': tid,
                'rank': rank,
                'solved': solved,
                'penalty': penalty,
                'problems': team_problems,
            })

        if len(standings['entries']) == 0 or len(standings['problems']) == 0:
            raise Exception('Scoreboard is empty.')

        return standings

    def login(self, session: requests.Session) -> None:
        r = session.get(self._options.login_url)
        r.raise_for_status()

        doc = bs4.BeautifulSoup(r.text, 'html5lib')
        form = doc.select('#loginform form')[0]

        params = {}
        for kv in form.select('input[type=hidden]'):
            params[kv.attrs['name']] = kv.attrs['value']
        params['_username'] = self._options.login_user
        params['_password'] = self._options.login_password

        r = session.post(self._options.login_url, params)
        r.raise_for_status()

        doc = bs4.BeautifulSoup(r.text, 'html5lib')
        alerts = doc.select('#loginform .login-content .alert')
        if alerts:
            raise Exception('Login failed: %s' % alerts[0].get_text())
