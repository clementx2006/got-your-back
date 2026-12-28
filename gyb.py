#!/usr/bin/env python3
#
# Got Your Back
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""\n%s\n\nGot Your Back (GYB) is a command line tool which allows users to
backup and restore their Gmail.

For more information, see https://github.com/clementx2006/got-your-back
"""

global __name__, __author__, __email__, __version__, __license__
__program_name__ = 'Got Your Back: Gmail Backup'
__author__ = 'Jay Lee'
__email__ = 'jay0lee@gmail.com'
__version__ = '1.97+cx.6'
__license__ = 'Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0)'
FORK_REPOSITORY = 'clementx2006/got-your-back'
__website__ = f'https://github.com/{FORK_REPOSITORY}'
__db_schema_version__ = '6'
__db_schema_min_version__ = '6'        #Minimum for restore

global extra_args, options, allLabelIds, allLabels, gmail, reserved_labels, thread_msgid_map
extra_args = {'prettyPrint': False}
allLabelIds = dict()
allLabels = dict()
reserved_labels = ['inbox', 'spam', 'trash', 'unread', 'starred', 'important',
  'sent', 'draft', 'chat', 'chats', 'migrated', 'todo', 'todos', 'buzz',
  'bin', 'allmail', 'drafts', 'archive', 'archived', 'muted']
system_labels = ['INBOX', 'SPAM', 'TRASH', 'UNREAD', 'STARRED', 'IMPORTANT',
                 'SENT', 'DRAFT', 'CATEGORY_PERSONAL', 'CATEGORY_SOCIAL',
                 'CATEGORY_PROMOTIONS', 'CATEGORY_UPDATES', 'CATEGORY_FORUMS']
thread_msgid_map = {}
mbox_extensions = ['mbx', 'mbox', 'eml']

import argparse
from csv import DictReader
import importlib
from io import BytesIO
import sys
import os
import os.path
from importlib.metadata import version as lib_version
import ipaddress
import multiprocessing
from urllib.parse import urlencode, urlparse, parse_qs
import wsgiref.simple_server
import wsgiref.util
import time
import calendar
import random
import struct
import platform
import datetime
import socket
import sqlite3
import ssl
import email
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import (format_datetime,
                         make_msgid)
import hashlib
import re
import string
from itertools import islice, chain
import base64
import json
import xml.etree.ElementTree as etree
from urllib.parse import urlencode
import configparser
import webbrowser
import threading
import tempfile
import stat
import shutil
from http.client import IncompleteRead
from collections import deque
from contextlib import closing
from pathlib import Path
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Optional
from gyb_review import compare_mime, brief
import gyb_health

# Force use of our limited CA file
if getattr(sys, 'frozen', False):
  CA_CERTS_PEM = os.path.join(os.path.dirname(sys.executable), 'lib', 'cacerts.pem')
  if not os.path.isfile(CA_CERTS_PEM) and hasattr(sys, '_MEIPASS'):
    CA_CERTS_PEM = os.path.join(sys._MEIPASS, 'cacerts.pem')
  if not os.path.isfile(CA_CERTS_PEM):
    CA_CERTS_PEM = os.path.join(os.path.dirname(sys.executable), 'cacerts.pem')
else:
  CA_CERTS_PEM = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'cacerts.pem')
  if not os.path.isfile(CA_CERTS_PEM):
    CA_CERTS_PEM = 'cacerts.pem'
os.environ['REQUESTS_CA_BUNDLE'] = CA_CERTS_PEM
os.environ['DEFAULT_CA_BUNDLE_PATH'] = CA_CERTS_PEM
os.environ['HTTPLIB2_CA_CERTS'] = CA_CERTS_PEM
os.environ['SSL_CERT_FILE'] = CA_CERTS_PEM

import httplib2
import google.oauth2.service_account
import google_auth_oauthlib.flow
import google_auth_httplib2
import google.oauth2.id_token
import googleapiclient
from googleapiclient.discovery import build, build_from_document, V2_DISCOVERY_URI
from googleapiclient.http import MediaIoBaseUpload
import googleapiclient.errors

import fmbox
import labellang
from gyb_version import parse_fork_version

def getGYBVersion(divider="\n"):
  api_client_ver = lib_version('google-api-python-client')
  return ('Got Your Back %s~DIV~%s~DIV~%s - %s~DIV~Python %s.%s.%s %s-bit \
%s~DIV~google-api-client %s~DIV~%s %s' % (__version__, __website__, __author__, __email__,
sys.version_info[0], sys.version_info[1], sys.version_info[2],
struct.calcsize('P')*8, sys.version_info[3], api_client_ver, platform.platform(),
platform.machine())).replace('~DIV~', divider)

USER_AGENT = getGYBVersion(' | ')
# Override and wrap google_auth_httplib2 request methods so that the
# user-agent string is inserted into HTTP request headers.
def _request_with_user_agent(request_method):
  """Inserts the user-agent header kwargs sent to a method."""
  def wrapped_request_method(self, *args, **kwargs):
    if kwargs.get('headers') is not None:
      if kwargs['headers'].get('user-agent'):
        if USER_AGENT not in kwargs['headers']['user-agent']:
          # Save the existing user-agent header and tack on the user-agent.
          kwargs['headers']['user-agent'] = '%s %s' % (USER_AGENT, kwargs['headers']['user-agent'])
      else:
        kwargs['headers']['user-agent'] = USER_AGENT
    else:
      kwargs['headers'] = {'user-agent': USER_AGENT}
    # A credential refresh can recursively resend the same Gmail request.
    units = active_gmail_cost.get()
    if not units or not isinstance(self, google_auth_httplib2.AuthorizedHttp):
      return request_method(self, *args, **kwargs)
    if sending_gmail.get():
      gmail_limiter.acquire(units)
    token = sending_gmail.set(True)
    try:
      return request_method(self, *args, **kwargs)
    finally:
      sending_gmail.reset(token)
  return wrapped_request_method

google_auth_httplib2.Request.__call__ = _request_with_user_agent(
  google_auth_httplib2.Request.__call__)
google_auth_httplib2.AuthorizedHttp.request = _request_with_user_agent(
  google_auth_httplib2.AuthorizedHttp.request)

OFFLINE_ACTIONS = ('verify-local', 'repair-local', 'repair-review', 'integrity-report',
                   'health-report', 'snapshot-db')


def SetupOptionParser(argv):
  tls_choices = ['TLSv1_2', 'TLSv1_3']
  tls_min_default = tls_choices[-1]
  parser = argparse.ArgumentParser(add_help=False)
  parser.add_argument('--email',
    dest='email',
    help='Full email address of user or group to act against')
  action_choices = ['backup','backup-chat', *OFFLINE_ACTIONS,
    'restore', 'restore-group', 'restore-mbox',
    'count', 'purge', 'purge-labels', 'print-labels', 'estimate', 'quota', 'reindex', 'revoke',
    'split-mbox', 'create-project', 'delete-projects', 'check-service-account', 'create-label']
  parser.add_argument('--action',
    choices=action_choices,
    dest='action',
    default='backup',
    help='Action to perform. Default is backup.')
  parser.add_argument('--search',
    dest='gmail_search',
    default='-is:chat',
    help='Optional: On backup, estimate, count and purge, Gmail search to \
scope operation against')
  parser.add_argument('--local-folder',
    dest='local_folder',
    help='Required for ' + ', '.join(OFFLINE_ACTIONS) +
         '. Default on backup, restore and estimate is GYB-GMail-Backup-<email>',
    default='XXXuse-email-addressXXX')
  parser.add_argument('--snapshot-keep', type=int, metavar='N',
    help='With snapshot-db, retain the latest N database snapshots (default 14, minimum 1).')
  parser.add_argument('--label-restored',
    action='append',
    dest='label_restored',
    help='Optional: On restore, all messages will additionally receive \
this label. For example, "--label_restored gyb-restored" will label all \
uploaded messages with a gyb-restored label.',
    default=[])
  parser.add_argument('--label-prefix',
                      action='append',
                      dest='label_prefix',
                      help='Optional: On restore, all labels will additionally receive \
  this prefix label. For example, "--label-prefix gyb-archive" will become main label of all \
  uploaded labels with a gyb-archive label. \
  ATTENTION - This is not compatible with --label-strip \
  ATTENTION - this will also create one INBOX and SENT specific label',
                      default=[])
  parser.add_argument('--strip-labels',
    dest='strip_labels',
    action='store_true',
    default=False,
    help='Optional: On restore and restore-mbox, strip existing labels from \
messages except for those explicitly declared with the --label-restored \
parameter.')
  parser.add_argument('--vault',
    action='store_true',
    default=None,
    dest='vault',
    help='Optional: On restore and restore-mbox, restored messages will not be\
visible in user\'s Gmail but are subject to Vault discovery/retention.')
  parser.add_argument('--service-account',
    action='store_true',
    dest='service_account',
    help='Google Workspace only. Use OAuth 2.0 Service \
Account to authenticate.')
  parser.add_argument('--use-admin',
    dest='use_admin',
    help='Optional: On restore-group, authenticate as this admin user.')
  parser.add_argument('--spam-trash',
    dest='spamtrash',
    action='store_true',
    help='Optional: Include Spam and Trash folders in backup, estimate and count actions. This is always enabled for purge.')
  parser.add_argument('--stats',
    action='store_true',
    help='Print performance statistics at the end of the operation.')
  parser.add_argument('--quota-per-minute',
    type=int,
    default=DEFAULT_GMAIL_QUOTA,
    metavar='UNITS',
    help='Gmail quota budget per minute (60-6000; default: 2400).')
  parser.add_argument('--batch-size',
    dest='batch_size',
    metavar='{1 - 100}',
    type=int,
    choices=list(range(1,101)),
    default=0, # default of 0 means use per action default
    help='Maximum operations per batch (reads and restores capped at 50).')
  parser.add_argument('--noresume', 
    action='store_true',
    help='Optional: On restores, start from beginning. Default is to resume \
where last restore left off.')
  parser.add_argument('--fast-incremental',
    dest='refresh',
    action='store_false',
    default=True,
    help='Optional: On backup, skips refreshing labels for existing message')
  parser.add_argument('--verify-online', action='store_true',
    help='On backup, check existing hashes locally and compare eligible messages with Gmail.')
  parser.add_argument('--verify-limit', type=int, metavar='N',
    help='Limit existing messages selected for raw Gmail comparisons with --verify-online.')
  selection = parser.add_mutually_exclusive_group()
  selection.add_argument('--repair-message', action='append', metavar='ID',
    help='Review or approve a staged repair by Gmail message ID. Repeat to select more.')
  selection.add_argument('--repair-all', action='store_true',
    help='Approve all eligible staged repairs in this backup with repair-local.')
  parser.add_argument('--dry-run', action='store_true',
    help='Preview repair-local decisions without writing anything.')
  parser.add_argument('--debug',
    action='store_true',
    dest='debug',
    help='Turn on verbose debugging and connection information \
(troubleshooting)')
  parser.add_argument('--memory-limit',
    dest='memory_limit',
    type=int,
    default=0,
    help='Limit in megabytes batch requests allow. Prevents memory issues.')
  if tls_choices:
    parser.add_argument('--tls-min-version',
      dest='tls_min_version',
      default=tls_min_default,
      choices=tls_choices,
      help='Set minimum version of TLS HTTPS connections require. Default is TLSv1_3')
    parser.add_argument('--tls-max-version',
      dest='tls_max_version',
      default=None,
      choices=tls_choices,
      help='Set maximum version of TLS HTTPS connections use. Default is no max')
  parser.add_argument('--ca-file',
    dest='ca_file',
    default=None,
    help='specify a certificate authority to use for validating HTTPS hosts.')
  parser.add_argument('--extra-reserved-labels',
    dest='extra_reserved_labels',
    nargs='+',
    help='extra labels that should be treated as reserved.')
  parser.add_argument('--extra-system-labels',
    dest='extra_system_labels',
    nargs='+',
    help='extra labels that should be treated as system labels.')
  parser.add_argument('--config-folder',
    dest='config_folder',
    help='Optional: Alternate folder to store config and credentials',
    default=getProgPath())
  parser.add_argument('--cleanup',
          action='store_true',
          dest='cleanup',
          help='Attempt to cleanup Message-Id, From and Date headers on restore to avoid issues. MAKES PERMANENT CHANGES TO RESTORED MESSAGES.')
  now_date_header = email.utils.formatdate(localtime=True)
  parser.add_argument('--cleanup-date',
          dest='cleanup_date',
          help=f'Date header to use if --cleanup is specified and IF message date header is missing or is not parsable. Format should look like "{now_date_header}". Defaults to now.',
          default=now_date_header)
  default_cleanup_from = 'GYB Restore <gyb-restore@gyb-restore.local>'
  parser.add_argument('--cleanup-from',
          dest='cleanup_from',
          help=f'From header to use if --cleanup is specified and IF message from header is missing or not parasable. Default is "{default_cleanup_from}". Use a similar format.',
          default=default_cleanup_from)
  parser.add_argument('--version',
    action='store_true',
    dest='version',
    help='print GYB version and quit')
  parser.add_argument('--short-version',
    action='store_true',
    dest='shortversion',
    help='Just print version and quit')
  parser.add_argument('--help',
    action='help',
    help='Display this message.')
  parsed = parser.parse_args(argv)
  if not MIN_GMAIL_QUOTA <= parsed.quota_per_minute <= MAX_GMAIL_QUOTA:
    parser.error('--quota-per-minute must be between 60 and 6000')
  if parsed.action in OFFLINE_ACTIONS and \
      parsed.local_folder in ('', 'XXXuse-email-addressXXX'):
    parser.error(f'{parsed.action} requires --local-folder')
  if parsed.snapshot_keep is None:
    parsed.snapshot_keep = 14
  elif parsed.action != 'snapshot-db' or parsed.snapshot_keep < 1:
    parser.error('--snapshot-keep requires snapshot-db and a positive integer')
  if parsed.verify_online and parsed.action != 'backup':
    parser.error('--verify-online requires backup')
  if parsed.verify_limit is not None and (not parsed.verify_online or parsed.verify_limit < 0):
    parser.error('--verify-limit requires --verify-online and a nonnegative integer')
  if parsed.action == 'repair-local' and not (parsed.repair_message or parsed.repair_all):
    parser.error('repair-local requires --repair-message ID or --repair-all')
  if parsed.repair_message and parsed.action not in ('repair-local', 'repair-review'):
    parser.error('--repair-message requires repair-local or repair-review')
  if (parsed.repair_all or parsed.dry_run) and parsed.action != 'repair-local':
    parser.error('--repair-all and --dry-run require repair-local')
  # argparse normally accepts unambiguous prefixes, even for bulk approval.
  if parsed.repair_all and '--repair-all' not in argv:
    parser.error('spell out --repair-all to approve bulk repair')
  return parsed

# from:
# https://developers.google.com/workspace/gmail/api/guides/quotas
# https://developers.google.com/admin-sdk/groups-migration/v1/reference/archive/insert
GOOGLEQUOTAS = {
  "groupsmigration.archive.insert": 1,
  "gmail.users.labels.create": 5,
  "gmail.users.labels.delete": 5,
  "gmail.users.labels.list": 1,
  "gmail.users.messages.batchDelete": 50,
  "gmail.users.messages.get": 60,
  "gmail.users.messages.import": 25,
  "gmail.users.messages.insert": 25,
  "gmail.users.messages.list": 5,
}


DEFAULT_GMAIL_QUOTA = 2400
MIN_GMAIL_QUOTA = 60
MAX_GMAIL_QUOTA = 6000


class PerformanceStats:
  def __init__(self, parsed):
    self.action = parsed.action
    self.budget = parsed.quota_per_minute
    self.batch_size = parsed.batch_size or 'default'
    self.started = time.monotonic()
    self.quota_units = 0
    self.reservations = 0
    self.limiter_wait = 0.0
    self.retry_rounds = 0
    self.rate_limit_results = 0
    self.backed_up = 0
    self.refreshed = 0
    self.compared = 0 if parsed.verify_online else None

  def report(self, status):
    elapsed = max(0, time.monotonic() - self.started)
    rate = self.backed_up * 60 / elapsed if elapsed else 0
    utilisation = (
        f'{self.quota_units * 6000 / (elapsed * self.budget):.2f}%'
        if elapsed >= 60 else 'n/a (run under 60s)')
    rows = [
      ('Action', self.action),
      ('Status', status),
      ('Quota budget/min', self.budget),
      ('Requested batch size', self.batch_size),
      ('Accounted quota units', self.quota_units),
      ('Quota reservations', self.reservations),
      ('Average quota utilisation', utilisation),
      ('Limiter wait', f'{self.limiter_wait:.1f}s'),
      ('GYB retry rounds', self.retry_rounds),
      ('Rate-limit results', self.rate_limit_results),
      ('Messages backed up', self.backed_up),
      ('Labels refreshed', self.refreshed),
      ('Elapsed time', f'{elapsed:.1f}s'),
      ('Backup rate/min', f'{rate:.2f}'),
      ('Backup rate/hour', f'{rate * 60:.2f}'),
    ]
    if self.compared is not None:
      rows.append(('Online comparisons', self.compared))
    lines = ['\nGYB Performance Summary', '-' * 44]
    lines.extend(f'{name + ":":<28}{value}'
                 for name, value in rows)
    lines.append('-' * 44)
    print('\n'.join(lines), file=sys.stderr)


run_stats = ContextVar('run_stats', default=None)


class GmailLimiter:
  """Pace dispatches and enforce a rolling minute even across batch sizes."""

  def __init__(self, budget=DEFAULT_GMAIL_QUOTA):
    if not MIN_GMAIL_QUOTA <= budget <= MAX_GMAIL_QUOTA:
      raise ValueError("Invalid Gmail quota budget")
    self.budget = budget
    self.lock = threading.Lock()
    self.history = deque()
    self.ready = 0

  def defer(self, deadline):
    with self.lock:
      self.ready = max(self.ready, deadline)

  def acquire(self, units):
    if units > self.budget:
      raise ValueError("Gmail batch exceeds the minute budget")
    stats = run_stats.get()
    with self.lock:
      started = time.monotonic() if stats is not None else 0
      while True:
        now = time.monotonic()
        while self.history and self.history[0][0] <= now:
          self.history.popleft()
        ready = self.ready
        if sum(cost for _, cost in self.history) + units > self.budget:
          ready = max(ready, self.history[0][0])
        if ready <= now:
          self.history.append((now + 60, units))
          self.ready = now + units * 60 / self.budget
          if stats is not None:
            stats.quota_units += units
            stats.reservations += 1
            stats.limiter_wait += now - started
          return
        time.sleep(ready - now)


gmail_limiter = GmailLimiter()
active_gmail_cost = ContextVar('active_gmail_cost', default=0)
sending_gmail = ContextVar('sending_gmail', default=False)
# Only use private multipart recovery and 401 hooks on a verified client.
# Other versions use the public single-request API with the same limiter.
BATCH_CLIENT_VERIFIED = lib_version('google-api-python-client') == '2.204.1'
MESSAGE_WRITES = ('gmail.users.messages.import', 'gmail.users.messages.insert')
READ_LIMIT = 50
IMPORT_LIMIT = 50


def gmailCost(request):
  if request.methodId == 'gmail.users.messages.get':
    formats = parse_qs(urlparse(request.uri).query).get('format')
    if formats in (['minimal'], ['metadata']):
      return 20
  return GOOGLEQUOTAS[request.methodId]


def getQuota(method):
  api = method.methodId.split('.')[0]
  if api == 'gmail':
    units = gmailCost(method)
    gmail_limiter.acquire(units)
    return units
  if api in buckets:
    buckets[api].get(method.methodId)
  return 0


class _UploadHttp:
  """Meter the session POST, status queries and data PUTs separately."""
  def __init__(self, http):
    self.http = http
    self.sent = False

  def __getattr__(self, name):
    return getattr(self.http, name)

  def request(self, *args, **kwargs):
    if self.sent:  # getQuota already reserved the first dispatch.
      gmail_limiter.acquire(active_gmail_cost.get())
    self.sent = True
    return self.http.request(*args, **kwargs)


def isResumableImport(method):
  return (getattr(method, 'methodId', None) == 'gmail.users.messages.import'
          and getattr(method, 'resumable', None) is not None)


def executeWithQuota(method):
  """Track the client's internal 401 replays as well as GYB retries."""
  token = active_gmail_cost.set(getQuota(method))
  try:
    if isResumableImport(method):
      http = _UploadHttp(method.http)
      # HttpRequest.execute loops indefinitely on repeated empty 308s.
      while True:
        previous = method.resumable_progress
        progress, response = method.next_chunk(http=http)
        if response is not None:
          return response
        if progress is None:
          raise ValueError("Missing Gmail upload result")
        if progress.resumable_progress <= previous:
          raise OSError("Gmail upload made no progress")
    return method.execute()
  finally:
    active_gmail_cost.reset(token)


class QuotaBucket:
  """
  basic token bucket for Google's rate limiting.

  https://developers.google.com/workspace/gmail/api/guides/quotas
  https://developers.google.com/admin-sdk/groups-migration/v1/reference/archive/insert
  """

  def __init__(self, size, interval, refill_size):
    """
    Parameters:
     size (int): how many total tokens the bucket can hold. It will start with this many.
     interval (float): How many seconds between refilling the bucket.
     refill_size (int): How many tokens to add during each refill.
    """
    self.size = size
    self.interval = interval
    self.refill_size = refill_size

    self.tokens = size
    self.lock = threading.Lock()
    self.fill_event = threading.Event()

    self.set_timer()

  def set_timer(self):
    t = threading.Timer(self.interval, self.fill)
    t.daemon = True
    t.start()

  def fill(self):
    self.set_timer()

    with self.lock:
      self.tokens = min(self.size, self.tokens + self.refill_size)
      self.fill_event.set()
      self.fill_event = threading.Event()

  def get(self, method):
    """
    Blocks until it has obtained enough tokens for the given method.

    Parameters:
      method (str): name of the API method to be called
    """
    try:
      needed = GOOGLEQUOTAS[method]
    except KeyError:
      systemErrorExit(1, "missing quota data for method: " + method)

    while True:
      my_event = None

      with self.lock:
        self.tokens -= needed
        if self.tokens >= 0:
          return

        needed = abs(self.tokens)
        self.tokens = 0
        my_event = self.fill_event

      # wait for the next fill to happen
      my_event.wait()


# Bucket names are the first segment of the method ID. Start here if you need
# to add rate limiting for an API group. Then add methods to the GOOGLEQUOTAS
# dictionary above.
buckets = {
    "groupsmigration": QuotaBucket(10, 1, 10),
}


def getProgPath():
  if os.environ.get('STATICX_PROG_PATH', False):
    # StaticX static executable
    return os.path.dirname(os.environ['STATICX_PROG_PATH'])
  elif getattr(sys, 'frozen', False):
    # PyInstaller exe
    return os.path.dirname(sys.executable)
  else:
    # Source code
    return os.path.dirname(os.path.realpath(__file__))

def getValidOauth2TxtCredentials(force_refresh=False):
  """Gets OAuth2 credentials which are guaranteed to be fresh and valid."""
  credentials = getOauth2TxtStorageCredentials()
  if (credentials and credentials.expired) or force_refresh:
    retries = 3
    for n in range(1, retries+1):
      try:
        req = google_auth_httplib2.Request(_createHttpObj())
        credentials.refresh(req)
        writeCredentials(credentials)
        break
      except google.auth.exceptions.RefreshError as e:
        systemErrorExit(18, str(e))
      except (google.auth.exceptions.TransportError, httplib2.ServerNotFoundError, RuntimeError) as e:
        if n != retries:
          waitOnFailure(n, retries, str(e))
          continue
        systemErrorExit(4, str(e))
  elif credentials is None or not credentials.valid:
    requestOAuthAccess()
    credentials = getOauth2TxtStorageCredentials()
  return credentials

def getOauth2TxtStorageCredentials():
  auth_as = options.use_admin if options.use_admin else options.email
  cfgFile = os.path.join(options.config_folder, '%s.cfg' % auth_as)
  oauth_string = readFile(cfgFile, continueOnError=True, displayError=False)
  if not oauth_string:
    return
  oauth_data = json.loads(oauth_string)
  oauth_data['type'] = 'authorized_user'
  if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
     os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
      oauth_data['token_uri'] = 'https://oauth2.mtls.googleapis.com/token'
  else:
      oauth_data['token_uri'] = 'https://oauth2.googleapis.com/token'
  google.oauth2.credentials._GOOGLE_OAUTH2_TOKEN_ENDPOINT = oauth_data['token_uri']
  creds = google.oauth2.credentials.Credentials.from_authorized_user_info(oauth_data)
  creds.token = oauth_data.get('token', oauth_data.get('auth_token', ''))
  creds._id_token = oauth_data.get('id_token_jwt', oauth_data.get('id_token', None))
  token_expiry = oauth_data.get('token_expiry', '1970-01-01T00:00:01Z')
  creds.expiry = datetime.datetime.strptime(token_expiry, '%Y-%m-%dT%H:%M:%SZ')
  return creds

def getOAuthClientIDAndSecret():
  """Retrieves the OAuth client ID and client secret from JSON."""
  MISSING_CLIENT_SECRETS_MESSAGE = """Please configure a project

To make GYB run you will need to populate the client_secrets.json file. Try
running:

%s --action create-project --email %s

""" % (sys.argv[0], options.email)
  filename = os.path.join(options.config_folder, 'client_secrets.json')
  cs_data = readFile(filename, continueOnError=True, displayError=True)
  if not cs_data:
    systemErrorExit(14, MISSING_CLIENT_SECRETS_MESSAGE)
  try:
    cs_json = json.loads(cs_data)
    client_id = cs_json['installed']['client_id']
    # chop off .apps.googleusercontent.com suffix as it's not needed
    # and we need to keep things short for the Auth URL.
    client_id = re.sub(r'\.apps\.googleusercontent\.com$', '', client_id)
    client_secret = cs_json['installed']['client_secret']
  except (ValueError, IndexError, KeyError):
    systemErrorExit(3, 'the format of your client secrets file:\n\n%s\n\n'
                    'is incorrect. Please recreate the file.' % filename)
  return (client_id, client_secret)

def requestOAuthAccess():
  auth_as = options.use_admin if options.use_admin else options.email
  credentials = getOauth2TxtStorageCredentials()
  if credentials and credentials.valid:
    return
  client_id, client_secret = getOAuthClientIDAndSecret()
  possible_scopes = ['https://www.googleapis.com/auth/gmail.modify', # Gmail modify
                     'https://www.googleapis.com/auth/gmail.readonly', # Gmail readonly
                     'https://www.googleapis.com/auth/gmail.insert https://www.googleapis.com/auth/gmail.labels', # insert and labels
                     'https://mail.google.com/', # Gmail Full Access
                     '', # No Gmail
                     'https://www.googleapis.com/auth/apps.groups.migration', # Groups Archive Restore
                     'https://www.googleapis.com/auth/drive.appdata'] # Drive app config (used for quota)
  selected_scopes = [' ', ' ', ' ', '*', ' ', '*', '*']
  menu = '''Select the actions you wish GYB to be able to perform for %s

[%s]  0)  Gmail Backup And Restore - read/write mailbox access
[%s]  1)  Gmail Backup Only - read-only mailbox access
[%s]  2)  Gmail Restore Only - write-only mailbox access and label management
[%s]  3)  Gmail Full Access - read/write mailbox access and message purge
[%s]  4)  No Gmail Access

[%s]  5)  Groups Restore - write to Google Workspace Groups Archive
[%s]  6)  Storage Quota - Drive app config scope used for --action quota

      7)  Continue
'''
  os.system(['clear', 'cls'][os.name == 'nt'])
  while True:
    selection = input(menu % tuple([auth_as]+selected_scopes))
    try:
      if int(selection) > -1 and int(selection) <= 6:
        if selected_scopes[int(selection)] == ' ':
          selected_scopes[int(selection)] = '*'
          if int(selection) > -1 and int(selection) <= 4:
            for i in range(0,5):
              if i == int(selection):
                continue
              selected_scopes[i] = ' '
        else:
          selected_scopes[int(selection)] = ' '
      elif selection == '7':
        at_least_one = False
        for i in range(0, len(selected_scopes)):
          if selected_scopes[i] in ['*',]:
            if i == 4:
              continue
            at_least_one = True
        if at_least_one:
          break
        else:
          os.system(['clear', 'cls'][os.name == 'nt'])
          print("YOU MUST SELECT AT LEAST ONE SCOPE!\n")
          continue
      else:
        os.system(['clear', 'cls'][os.name == 'nt'])
        print('NOT A VALID SELECTION!\n')
        continue
      os.system(['clear', 'cls'][os.name == 'nt'])
    except ValueError:
      os.system(['clear', 'cls'][os.name == 'nt'])
      print('NOT A VALID SELECTION!\n')
      continue
  scopes = ['email',]
  for i in range(0, len(selected_scopes)):
    if selected_scopes[i] == '*':
      scopes.append(possible_scopes[i])
  credentials = _run_oauth_flow(client_id, client_secret, scopes, access_type='offline', login_hint=auth_as)
  writeCredentials(credentials)

def writeCredentials(creds):
  auth_as = options.use_admin if options.use_admin else options.email
  cfgFile = os.path.join(options.config_folder, '%s.cfg' % auth_as)
  creds_data = {
    'token': creds.token,
    'refresh_token': creds.refresh_token,
    'token_uri': creds.token_uri,
    'client_id': creds.client_id,
    'client_secret': creds.client_secret,
    'id_token': creds.id_token,
    'token_expiry': creds.expiry.strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
  expected_iss = ['https://accounts.google.com', 'accounts.google.com']
  if _getValueFromOAuth('iss', creds) not in expected_iss:
    systemErrorExit(13, 'Wrong OAuth 2.0 credentials issuer. Got %s, expected one of %s' % (_getValueFromOAuth('iss', creds), ', '.join(expected_iss)))
  creds_data['decoded_id_token'] = _decodeIdToken(creds)
  data = json.dumps(creds_data, indent=2, sort_keys=True)
  writeFile(cfgFile, data)

def _decodeIdToken(credentials=None):
  credentials = credentials if credentials is not None else getValidOauth2TxtCredentials()
  httpc = google_auth_httplib2.Request(_createHttpObj())
  return google.oauth2.id_token.verify_oauth2_token(
    credentials.id_token,
    httpc,
    clock_skew_in_seconds=10)

def _getValueFromOAuth(field, credentials=None):
  id_token = _decodeIdToken(credentials)
  return id_token.get(field, 'Unknown')

#
# Read a file
#
def readFile(filename, mode='r', continueOnError=False, displayError=True, encoding=None):
  try:
    if filename != '-':
      if not encoding:
        with open(os.path.expanduser(filename), mode) as f:
          return f.read()
      with codecs.open(os.path.expanduser(filename), mode, encoding) as f:
        content = f.read()
# codecs does not strip UTF-8 BOM (ef:bb:bf) so we must
        if not content.startswith(codecs.BOM_UTF8):
          return content
        return content[3:]
    return unicode(sys.stdin.read())
  except IOError as e:
    if continueOnError:
      if displayError:
        sys.stderr.write(str(e))
      return None
    systemErrorExit(6, e)
  except (LookupError, UnicodeDecodeError, UnicodeError) as e:
    systemErrorExit(2, str(e))

def latestForkRelease(releases, include_prereleases=False):
  """GitHub returns publication order, which can include older maintenance releases."""
  latest = None
  for release in releases:
    if not isinstance(release, dict) or release.get('draft'):
      continue
    if release.get('prerelease') and not include_prereleases:
      continue
    tag = release.get('tag_name')
    version = parse_fork_version(tag)
    if version is None:
      continue
    url = f'{__website__}/releases/tag/{tag}'
    if release.get('html_url', url) not in (url, url.replace('+', '%2B')):
      continue
    if latest is None or version > latest[0]:
      latest = (version, release, url)
  return latest


def doGYBCheckForUpdates(forceCheck=False, debug=False):
  last_update_check_file = os.path.join(options.config_folder, 'lastcheck.txt')
  now_time = calendar.timegm(time.gmtime())
  if not forceCheck:
    if os.path.isfile(os.path.join(options.config_folder, 'noupdatecheck.txt')):
      return
    last_check = readFile(last_update_check_file, continueOnError=True, displayError=False)
    if last_check and last_check.isdigit() and int(last_check) > now_time-604800:
      return

  current_version = parse_fork_version(__version__)
  if current_version is None:
    return
  check_url = f'https://api.github.com/repos/{FORK_REPOSITORY}/releases?per_page=100'
  headers = {'Accept': 'application/vnd.github.v3.text+json',
             'User-Agent': getGYBVersion(' | ')}
  try:
    response, content = _createHttpObj(timeout=10).request(check_url, 'GET', headers=headers)
    releases = json.loads(content)
    if response.status != 200 or not isinstance(releases, list):
      raise ValueError('Invalid GitHub releases response')
    latest = latestForkRelease(releases, include_prereleases=forceCheck)
  except (httplib2.HttpLib2Error, OSError, ValueError):
    if forceCheck:
      systemErrorExit(4, 'GYB latest fork version information not available')
    return

  if latest is None and forceCheck:
    systemErrorExit(4, 'No GYB fork releases available')
  writeFile(last_update_check_file, str(now_time), continueOnError=True, displayError=forceCheck)
  if latest is None:
    return
  latest_version, release, url = latest
  if forceCheck or latest_version > current_version:
    print(f'Version Check:\n Current: {current_version}\n Latest: {latest_version}')
  if latest_version <= current_version:
    return
  announcement = release.get('body_text') or 'No details about this release'
  sys.stderr.write(f'\nGYB {latest_version} release notes:\n\n{announcement}\n')
  try:
    print(f'\nPress CTRL+C to open {url} or wait 15 seconds to continue. '
          'GYB checks weekly. Create noupdatecheck.txt in your config folder to disable checks.')
    time.sleep(15)
  except KeyboardInterrupt:
    webbrowser.open(url)
    print('GYB exiting for update...')
    sys.exit(0)


def getAPIVer(api):
  if api == 'oauth2':
    return 'v2'
  elif api == 'gmail':
    return 'v1'
  elif api == 'groupsmigration':
    return 'v1'
  elif api == 'drive':
    return 'v2'
  return 'v1'

def getAPIScope(api):
  if api == 'gmail':
    return ['https://mail.google.com/']
  elif api == 'groupsmigration':
    return ['https://www.googleapis.com/auth/apps.groups.migration']
  elif api == 'drive':
    return ['https://www.googleapis.com/auth/drive.appdata']

def get_cert_files():
    return (os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE'),
            os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'),
            None)

def getClientOptions():
    client_options = {}
    if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
       os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
        client_options['client_encrypted_cert_source'] = get_cert_files
    return client_options

def buildGAPIObject(api, httpc=None):
  if not httpc:
    credentials = getValidOauth2TxtCredentials()
    httpc = google_auth_httplib2.AuthorizedHttp(credentials, _createHttpObj())
  if options.debug:
    extra_args['prettyPrint'] = True
  if os.path.isfile(os.path.join(options.config_folder, 'extra-args.txt')):
    config = configparser.ConfigParser()
    config.optionxform = str
    config.read(os.path.join(options.config_folder, 'extra-args.txt'))
    extra_args.update(dict(config.items('extra-args')))
  version = getAPIVer(api)
  client_options = getClientOptions()
  if api in ['drive', 'oauth2']:
    discoveryServiceUrl = None
  else:
    discoveryServiceUrl = V2_DISCOVERY_URI
  try:
    service = build(
            api,
            version,
            http=httpc,
            cache_discovery=False,
            client_options=client_options,
            discoveryServiceUrl=discoveryServiceUrl,
            static_discovery=False,
            num_retries=10)
  except googleapiclient.errors.UnknownApiNameOrVersion:
    disc_file = os.path.join(options.config_folder, f'{api}-{version}.json')
    if os.path.isfile(disc_file):
      with open(disc_file, 'r') as f:
        discovery = f.read()
      service = build_from_document(discovery,
        http=httpc)
    else:
      print('No online discovery doc and %s does not exist locally'
        % disc_file)
      raise
  if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
       os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
           root_url = service._rootDesc.get('rootUrl')
           mtls_root_url = service._rootDesc.get('mtlsRootUrl')
           if not mtls_root_url:
               if api == 'oauth2':
                   # OA2 API is broken on mTLS, just use regular host
                   mtls_root_url = root_url
               else:
                   mtls_root_url = re.sub(r'googleapis\.com',
                                          'mtls.googleapis.com',
                                          root_url)
           base_url = service._rootDesc.get('baseUrl')
           base_url_suffix = base_url.replace(root_url, '')
           mtls_base_url = f'{mtls_root_url}{base_url_suffix}'

           # force TLS URLs
           service._rootDesc['baseUrl'] = mtls_base_url
           service._rootDesc['rootUrl'] = mtls_root_url
           service._baseUrl = mtls_base_url
           # rebuild functions like batch with TLS URL
           service._add_basic_methods(
                   service._resourceDesc,
                   service._rootDesc,
                   service._schema)
  return service

def buildGAPIServiceObject(api, soft_errors=False):
  global extra_args
  auth_as = options.use_admin if options.use_admin else options.email
  scopes = getAPIScope(api)
  credentials = getSvcAcctCredentials(scopes, auth_as)
  if options.debug:
    extra_args['prettyPrint'] = True
  if os.path.isfile(os.path.join(options.config_folder, 'extra-args.txt')):
    config = configparser.ConfigParser()
    config.optionxform = str
    ex_args_file = os.path.join(options.config_folder, 'extra-args.txt')
    config.read(ex_args_file)
    extra_args.update(dict(config.items('extra-args')))
  httpc = _createHttpObj()
  request = google_auth_httplib2.Request(httpc)
  credentials.refresh(request)
  version = getAPIVer(api)
  client_options = getClientOptions()
  if api in ['drive', 'oauth2']:
    discoveryServiceUrl = None
  else:
    discoveryServiceUrl = V2_DISCOVERY_URI
  try:
    service = build(
            api,
            version,
            http=httpc,
            cache_discovery=False,
            client_options=client_options,
            discoveryServiceUrl=discoveryServiceUrl,
            static_discovery=False,
            num_retries=10)
    service._http = google_auth_httplib2.AuthorizedHttp(credentials, http=httpc)
    return service
  except (httplib2.ServerNotFoundError, RuntimeError) as e:
    systemErrorExit(4, e)
  except google.auth.exceptions.RefreshError as e:
    if isinstance(e.args, tuple):
      e = e.args[0]
    systemErrorExit(5, e)

def retryAfter(error):
  headers = getattr(error, 'resp', {}) or {}
  value = headers.get('retry-after') or headers.get('Retry-After')
  if not value:
    return 0
  try:
    return max(0, int(value))
  except (TypeError, ValueError):
    try:
      return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
      return 0


def _backoff(n, retries, reason, minimum=0):
    wait_on_fail = (2 ** n) if (2 ** n) < 60 else 60
    randomness = float(random.randint(1,1000)) / 1000
    wait_on_fail = max(minimum, wait_on_fail + randomness)
    if n > 3:
        sys.stderr.write('\nTemp error %s. Backing off %s seconds...'
          % (reason, int(wait_on_fail)))
    time.sleep(wait_on_fail)
    if n > 3:
      sys.stderr.write('attempt %s/%s\n' % (n+1, retries))

NETWORK_ERRORS = (OSError, IncompleteRead, httplib2.error.ServerNotFoundError)
MAX_ATTEMPTS = 10
RATE_LIMIT_REASONS = ('rateLimitExceeded', 'userRateLimitExceeded', 'RATE_LIMIT_EXCEEDED')


def httpErrorInfo(error):
  if isinstance(error, googleapiclient.errors.BatchError) and error.resp is None:
    # Invalid MIME headers have no HTTP status. Don't mask the parse error.
    return 0, 'invalidBatchResponse'
  status = int(error.resp.status)
  try:
    detail = json.loads(error.content)['error']
  except (ValueError, TypeError, KeyError):
    return status, status
  reason = status
  if isinstance(detail, dict):
    # Gmail's legacy errors and Google RPC ErrorInfo can coexist.
    for field in ('errors', 'details'):
      entries = detail.get(field)
      if not isinstance(entries, list):
        continue
      for entry in entries:
        if isinstance(entry, dict) and entry.get('reason'):
          if entry['reason'] in RATE_LIMIT_REASONS:
            return status, entry['reason']
          if reason == status:
            reason = entry['reason']
  return status, reason


def errorSummary(error):
  # HttpError.__str__ includes the full request URL, including search terms.
  if isinstance(error, googleapiclient.errors.HttpError):
    status, reason = httpErrorInfo(error)
    return f"{status}: {getattr(error, 'reason', 'HTTP error')} - {reason}"
  return str(error)


def transient(error):
  if isinstance(error, NETWORK_ERRORS):
    return True
  if not isinstance(error, googleapiclient.errors.HttpError):
    return False
  status, reason = httpErrorInfo(error)
  return (status in (408, 429) or 500 <= status < 600 or
          reason in RATE_LIMIT_REASONS or reason == 'backendError')


def recoverBatchResults(batch, pending, results):
  # The client parses parts before running *any* callbacks. A missing part
  # or failed 401 replay can strand successful siblings in _responses.
  for key, request in pending.items():
    if key in results or key not in batch._responses:
      continue
    resp, content = batch._responses[key]
    if resp.status == 401:
      continue  # Use the error from the unsuccessful auth replay.
    try:
      if resp.status >= 300:
        raise googleapiclient.errors.HttpError(resp, content)
      results[key] = (request.postproc(resp, content), None)
    except (googleapiclient.errors.HttpError, ValueError, KeyError, IndexError, TypeError) as error:
      results[key] = (None, error)


def quotaRejected(error):
  """Only an explicit quota rejection is safe to retry for a message write."""
  if not isinstance(error, googleapiclient.errors.HttpError):
    return False
  status, reason = httpErrorInfo(error)
  return status == 429 or (status == 403 and reason in RATE_LIMIT_REASONS)


def sendGmailBatch(gmail, requests):
  """One attempt. Use only public APIs outside the tested multipart client."""
  if not BATCH_CLIENT_VERIFIED:
    (key, request), = requests.items()
    try:
      return {key: (executeWithQuota(request), None)}
    except NETWORK_ERRORS + (googleapiclient.errors.HttpError, ValueError) as error:
      return {key: (None, error)}

  batch = gmail.new_batch_http_request()
  results = {}

  def collect(key, response, error):
    results[key] = (response, error)

  for key, request in requests.items():
    batch.add(request, request_id=key, callback=collect)

  # The client can issue a second multipart POST for just the 401 subset.
  # Charge at dispatch using the actual order of each POST.
  dispatch = batch._execute

  def send(http, order, parts):
    units = sum(gmailCost(requests[key]) for key in order)
    gmail_limiter.acquire(units)
    token = active_gmail_cost.set(units)
    try:
      return dispatch(http, order, parts)
    finally:
      active_gmail_cost.reset(token)

  batch._execute = send
  missing = RuntimeError("missing Gmail batch response")
  try:
    batch.execute()
  except NETWORK_ERRORS + (googleapiclient.errors.HttpError, google.auth.exceptions.RefreshError,
                           KeyError, ValueError, IndexError, TypeError) as error:
    missing = error
    recoverBatchResults(batch, requests, results)
  finally:
    del batch._execute  # break the bound-method cycle holding raw messages
  for key in requests:
    results.setdefault(key, (None, missing))
  return results


def quotaBatches(requests, limit, budget):
  """Split requests without exceeding count or quota limits."""
  pending = {}
  units = 0
  for key, request in requests.items():
    cost = gmailCost(request)
    if cost > budget:
      raise ValueError("Gmail request exceeds the minute budget")
    if pending and (len(pending) >= limit or units + cost > budget):
      yield pending
      pending = {}
      units = 0
    pending[key] = request
    units += cost
  if pending:
    yield pending


def gmailBatchResults(gmail, requests, limit, may_retry):
  """Yield each resolved request once, before waiting for unresolved ones."""
  if not BATCH_CLIENT_VERIFIED:
    limit = 1  # Checkpoint each response before sending the next request.
  for pending in quotaBatches(requests, limit, gmail_limiter.budget):
    for attempt in range(1, MAX_ATTEMPTS + 1):
      results = sendGmailBatch(gmail, pending)
      stats = run_stats.get()
      if stats is not None:
        stats.rate_limit_results += sum(
            quotaRejected(error)
            for _, error in results.values())
      # A success callback can itself need Gmail (e.g. an uncached label).
      delay = max(retryAfter(err) for _, err in results.values())
      deadline = time.monotonic() + delay
      if delay:
        gmail_limiter.defer(deadline)
      for key in list(pending):
        response, error = results[key]
        if error is not None and attempt < MAX_ATTEMPTS and may_retry(error):
          retry_error = error
          continue
        del pending[key]
        yield key, response, error
      if not pending:
        break
      if stats is not None:
        stats.retry_rounds += 1
      _backoff(attempt, MAX_ATTEMPTS, errorSummary(retry_error), deadline - time.monotonic())


def executeReadBatch(gmail, requests, callback, connection=None):
  """Only messages.get may use the read retry policy."""
  if any(req.methodId != 'gmail.users.messages.get' for req in requests.values()):
    raise ValueError('Expected Gmail message reads')
  completed = 0
  failed = False
  payload_error = None
  for key, response, error in gmailBatchResults(gmail, requests, READ_LIMIT, transient):
    if error is None and (not isinstance(response, dict) or response.get('id') != key):
      error = ValueError("invalid Gmail message response")
    if error is not None:
      sys.stderr.write(f"\nGmail request failed for {key}: {errorSummary(error)}\n")
      failed = True
      continue
    try:
      if connection is None:
        saved = callback(key, response, None)
      else:
        with connection:
          saved = callback(key, response, None)
      if saved is not False:  # Ordinary backups deliberately skip chats.
        completed += 1
        stats = run_stats.get()
        if stats is not None and connection is not None:
          if callback in (backup_message, backup_chat):
            stats.backed_up += 1
          elif callback is refresh_message:
            stats.refreshed += 1
          elif callback is verify_message:
            stats.compared += 1
            if options.refresh:
              stats.refreshed += 1
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
      # Keep valid siblings, even when an earlier item was malformed.
      if payload_error is None:
        payload_error = exc
  if payload_error is not None:
    raise payload_error
  if failed:
    sys.exit(1)
  return completed


def callGAPI(service, function, soft_errors=False, throw_reasons=[], retry_reasons=[], **kwargs):
  retries = MAX_ATTEMPTS
  parameters = kwargs.copy()
  parameters.update(extra_args)
  method = None
  for n in range(1, retries+1):
    try:
      # Retain the upload session on retry instead of starting a new import.
      if method is None or getattr(method, 'methodId', None) != 'gmail.users.messages.import':
        method = getattr(service, function)(**parameters) if function else service

      return executeWithQuota(method)
    except googleapiclient.errors.MediaUploadSizeError as e:
      sys.stderr.write('\nERROR: %s' % (e))
      if soft_errors:
        sys.stderr.write(' - Giving up.\n')
        return
      else:
        raise
    except NETWORK_ERRORS as e:
      if (getattr(method, 'methodId', None) in MESSAGE_WRITES
          and not isResumableImport(method)):
        # Only a resumable session can check whether Gmail accepted the data.
        sys.stderr.write("Unconfirmed Gmail write. Check Gmail before resuming.\n")
        raise
      if n == retries:
        if soft_errors:
          sys.stderr.write(f"\nNetwork error: {e} - Giving up.\n")
          return
        raise
      stats = run_stats.get()
      if stats is not None and getattr(method, 'methodId', '').startswith('gmail.'):
        stats.retry_rounds += 1
      _backoff(n, retries, e)
      continue
    except googleapiclient.errors.HttpError as e:
      http_status, reason = httpErrorInfo(e)
      stats = run_stats.get()
      if stats is not None and getattr(method, 'methodId', '').startswith('gmail.'):
        if http_status == 429 or (http_status == 403 and reason in RATE_LIMIT_REASONS):
          stats.rate_limit_results += 1
      if reason in throw_reasons:
        raise
      if getattr(method, 'methodId', None) in MESSAGE_WRITES and not isResumableImport(method):
        retry = quotaRejected(e)
        if http_status == 408 or http_status >= 500:
          sys.stderr.write("Unconfirmed Gmail write. Check Gmail before resuming.\n")
      else:
        retry = transient(e) or reason in retry_reasons
      if n != retries and retry:
        if stats is not None and getattr(method, 'methodId', '').startswith('gmail.'):
          stats.retry_rounds += 1
        _backoff(n, retries, reason, retryAfter(e))
        continue
      sys.stderr.write(f'\n{errorSummary(e)}\n')
      if soft_errors:
        sys.stderr.write(' - Giving up.\n')
        return
      else:
        sys.exit(int(http_status) if int(http_status) % 256 else 1)
    except google.auth.exceptions.RefreshError as e:
      sys.stderr.write('Error: Authentication Token Error - %s' % e)
      sys.exit(403)

def callGAPIpages(service, function, items='items',
 nextPageToken='nextPageToken', page_message=None, message_attribute=None,
 **kwargs):
  pageToken = None
  all_pages = list()
  total_items = 0
  while True:
    this_page = callGAPI(service, function,
      pageToken=pageToken, **kwargs)
    if this_page is None and items == 'messages':
      sys.exit('Missing Gmail message list response')
    if not this_page:
      this_page = {items: []}
    try:
      page_items = len(this_page[items])
    except KeyError:
      page_items = 0
    total_items += page_items
    if page_message:
      show_message = page_message
      try:
        show_message = show_message.replace('%%num_items%%', str(page_items))
      except (IndexError, KeyError):
        show_message = show_message.replace('%%num_items%%', '0')
      try:
        show_message = show_message.replace('%%total_items%%',
          str(total_items))
      except (IndexError, KeyError):
        show_message = show_message.replace('%%total_items%%', '0')
      if message_attribute:
        try:
          show_message = show_message.replace('%%first_item%%',
            str(this_page[items][0][message_attribute]))
          show_message = show_message.replace('%%last_item%%',
            str(this_page[items][-1][message_attribute]))
        except (IndexError, KeyError):
          show_message = show_message.replace('%%first_item%%', '')
          show_message = show_message.replace('%%last_item%%', '')
      rewrite_line(show_message)
    try:
      all_pages += this_page.get(items, [])
      pageToken = this_page[nextPageToken]
      if pageToken == '':
        return all_pages
    except (IndexError, KeyError):
      if page_message:
        sys.stderr.write('\n')
      return all_pages

VALIDEMAIL_PATTERN = re.compile(r'^[^@]+@[^@]+\.[^@]+$')

def getValidateLoginHint(login_hint):
  if login_hint:
    login_hint = login_hint.strip()
    if VALIDEMAIL_PATTERN.match(login_hint):
      return login_hint
  while True:
    login_hint = input('\nWhat is your Google Workspace admin email address? ').strip()
    if VALIDEMAIL_PATTERN.match(login_hint):
      return login_hint
    print('Error: that is not a valid email address')

def percentage(part, whole):
  return '{0:.2f}'.format(100 * float(part)/float(whole))

def shorten_url(long_url):
  simplehttp = _createHttpObj(timeout=10)
  url_shortnr = 'https://gyb-shortn.jaylee.us/create'
  headers = {'Content-Type': 'application/json',
             'User-Agent': getGYBVersion(' | ')}
  try:
    resp, content = simplehttp.request(url_shortnr, 'POST',
            f'{{"long_url": "{long_url}"}}', headers=headers)
  except Exception as e:
    return long_url
  if resp.status != 200:
    return long_url
  try:
    return json.loads(content).get('short_url', long_url)
  except Exception as e:
    print(content)
    return long_url

def _localhost_to_ip():
    '''returns IPv4 or IPv6 loopback address which localhost resolves to.
       If localhost does not resolve to valid loopback IP address then returns
       127.0.0.1'''
    # TODO gethostbyname() will only ever return ipv4
    # find a way to support IPv6 here and get preferred IP
    # note that IPv6 may be broken on some systems also :-(
    # for now IPv4 should do.
    local_ip = socket.gethostbyname('localhost')
    local_ipaddress = ipaddress.ip_address(local_ip)
    ip4_local_range = ipaddress.ip_network('127.0.0.0/8')
    ip6_local_range = ipaddress.ip_network('::1/128')
    if local_ipaddress not in ip4_local_range and \
       local_ipaddress not in ip6_local_range:
           local_ip = '127.0.0.1'
    return local_ip

def _wait_for_http_client(d):
    wsgi_app = google_auth_oauthlib.flow._RedirectWSGIApp(MESSAGE_LOCAL_SERVER_SUCCESS)
    wsgiref.simple_server.WSGIServer.allow_reuse_address = False
    # Convert hostn to IP since apparently binding to the IP
    # reduces odds of firewall blocking us
    local_ip = _localhost_to_ip()
    for port in range(8080, 8099):
        try:
            local_server = wsgiref.simple_server.make_server(
              local_ip,
              port,
              wsgi_app,
              handler_class=wsgiref.simple_server.WSGIRequestHandler
              )
            break
        except OSError:
            pass
    redirect_uri_format = (
        "http://{}:{}/" if d['trailing_slash'] else "http://{}:{}"
    )
    # provide redirect_uri to main process so it can formulate auth_url
    d['redirect_uri'] = redirect_uri_format.format(*local_server.server_address)
    # wait until main process provides auth_url
    # so we can open it in web browser.
    while 'auth_url' not in d:
        time.sleep(0.1)
    if d['open_browser']:
        webbrowser.open(d['auth_url'], new=1, autoraise=True)
    local_server.handle_request()
    authorization_response = wsgi_app.last_request_uri.replace("http", "https")
    d['code'] = authorization_response
    local_server.server_close()

def _wait_for_user_input(d):
    sys.stdin = open(0)
    code = input(MESSAGE_CONSOLE_AUTHORIZATION_CODE)
    d['code'] = code

MESSAGE_CONSOLE_AUTHORIZATION_PROMPT = '''\nGo to the following link in your browser:
\n\t{url}\n
IMPORTANT: If you get a browser error that the site can't be reached AFTER you
click the Allow button, copy the URL from the browser where the error occurred
and paste that here instead.
'''
MESSAGE_CONSOLE_AUTHORIZATION_CODE = 'Enter verification code or browser URL: '
MESSAGE_LOCAL_SERVER_SUCCESS = ('The authentication flow has completed. You may'
                                ' close this browser window and return to GYB.')

MESSAGE_AUTHENTICATION_COMPLETE = ('\nThe authentication flow has completed.\n')

class ShortURLFlow(google_auth_oauthlib.flow.InstalledAppFlow):
    def authorization_url(self, **kwargs):
        long_url, state = super(ShortURLFlow, self).authorization_url(**kwargs)
        short_url = shorten_url(long_url)
        return short_url, state


    def run_dual(self,
                 use_console_flow,
                 authorization_prompt_message='',
                 console_prompt_message='',
                 web_success_message='',
                 open_browser=True,
                 redirect_uri_trailing_slash=True,
                 **kwargs):
        if sys.platform == 'darwin':
            multiprocessing.set_start_method('fork')
        mgr = multiprocessing.Manager()
        d = mgr.dict()
        d['trailing_slash'] = redirect_uri_trailing_slash
        d['open_browser'] = use_console_flow
        http_client = multiprocessing.Process(target=_wait_for_http_client,
                                              args=(d,))
        user_input = multiprocessing.Process(target=_wait_for_user_input,
                                             args=(d,))
        http_client.start()
        # we need to wait until web server starts on avail port
        # so we know redirect_uri to use
        while 'redirect_uri' not in d:
            time.sleep(0.1)
        self.redirect_uri = d['redirect_uri']
        d['auth_url'], _ = self.authorization_url(**kwargs)
        print(MESSAGE_CONSOLE_AUTHORIZATION_PROMPT.format(url=d['auth_url']))
        user_input.start()
        userInput = False
        while True:
            time.sleep(0.1)
            if not http_client.is_alive():
                user_input.terminate()
                break
            elif not user_input.is_alive():
                userInput = True
                http_client.terminate()
                break
        while True:
            code = d['code']
            if code.startswith('http'):
                parsed_url = urlparse(code)
                parsed_params = parse_qs(parsed_url.query)
                code = parsed_params.get('code', [None])[0]
            try:
                kwargs = {'code': code}
                if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
                   os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
                       cert, key, _ = get_cert_files()
                       kwargs['cert'] = (cert, key)
                self.fetch_token(**kwargs)
                break
            except Exception as e:
                if not userInput:
                    controlflow.system_error_exit(8, str(e))
                display.print_error(str(e))
                _wait_for_user_input(d)
        sys.stdout.write(MESSAGE_AUTHENTICATION_COMPLETE)
        return self.credentials

def _run_oauth_flow(client_id, client_secret, scopes, access_type, login_hint=None):
    token_uri = 'https://oauth2.googleapis.com/token'
    if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
       os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
           token_uri = 'https://oauth2.mtls.googleapis.com/token'
    client_config = {
      'installed': {
        'client_id': client_id, 'client_secret': client_secret,
        'redirect_uris': ['http://localhost', 'urn:ietf:wg:oauth:2.0:oob'],
        'auth_uri': 'https://accounts.google.com/o/oauth2/v2/auth',
        'token_uri': token_uri
        }
      }
    flow = ShortURLFlow.from_client_config(client_config, scopes, autogenerate_code_verifier=True)
    kwargs = {'access_type': access_type}
    if login_hint:
        kwargs['login_hint'] = login_hint
    # Needs to be set so oauthlib doesn't puke when Google changes our scopes
    os.environ['OAUTHLIB_RELAX_TOKEN_SCOPE'] = 'true'
    flow.run_dual(use_console_flow=True, **kwargs)
    return flow.credentials

def getCRMService(login_hint):
  scope = 'https://www.googleapis.com/auth/cloud-platform'
  client_id = '297408095146-fug707qsjv4ikron0hugpevbrjhkmsk7.apps.googleusercontent.com'
  client_secret = 'qM3dP8f_4qedwzWQE1VR4zzU'
  credentials = _run_oauth_flow(client_id, client_secret, scope, 'online', login_hint)
  httpc = google_auth_httplib2.AuthorizedHttp(credentials)
  crm = build(
          'cloudresourcemanager',
          'v1',
          http=httpc,
          cache_discovery=False,
          static_discovery=False,
          discoveryServiceUrl=V2_DISCOVERY_URI,
          num_retries=10)
  return (crm, httpc)

GYB_PROJECT_APIS = 'https://raw.githubusercontent.com/jay0lee/got-your-back/master/project-apis.txt?'
def enableProjectAPIs(project_name, checkEnabled, httpc):
  parent = f'projects/{project_name}'
  anonhttpc = _createHttpObj()
  headers = {'User-Agent': getGYBVersion(' | ')}
  s, c = anonhttpc.request(GYB_PROJECT_APIS, 'GET', headers=headers)
  if s.status < 200 or s.status > 299:
    print('ERROR: tried to retrieve %s but got %s' % (GYB_PROJECT_APIS, s.status))
    sys.exit(0)
  apis = c.decode("utf-8").splitlines()
  serveu = build(
          'serviceusage',
          'v1',
          http=httpc,
          cache_discovery=False,
          static_discovery=False,
          discoveryServiceUrl=V2_DISCOVERY_URI,
          num_retries=10)
  if checkEnabled:
    enabledServices = callGAPIpages(serveu.services(), 'list', 'services',
                                    parent=parent, filter='state:ENABLED',
                                    fields='nextPageToken,services(name)')
    for enabled in enabledServices:
      service_name = enabled.get('name', '').split('/')[-1]
      if service_name in apis:
        print(' API %s already enabled...' % service_name)
        apis.remove(service_name)
      elif service_name:
        print(' API %s (non-GYB) is enabled (which is fine)' % service_name)
  for api in apis:
    while True:
      print(' enabling API %s...' % api)
      service_name = f'{parent}/services/{api}'
      try:
        callGAPI(serveu.services(), 'enable',
                 throw_reasons=['failedPrecondition'],
                 name=service_name)
        break
      except googleapiclient.errors.HttpError as e:
        print('\nThere was an error enabling %s. Please resolve error as described below:' % api)
        print
        print('\n%s\n' % e)
        print
        input('Press enter once resolved and we will try enabling the API again.')

def writeFile(filename, data, mode='wb', continueOnError=False, displayError=True):
  if isinstance(data, str):
    data = data.encode('utf-8')
  try:
    with open(os.path.expanduser(filename), mode) as f:
      f.write(data)
    return True
  except IOError as e:
    if continueOnError:
      if displayError:
        stderrErrorMsg(e)
      return False
    systemErrorExit(6, e)

def _createClientSecretsOauth2service(projectId):

  def _checkClientAndSecret(client_id, client_secret):
    url = 'https://www.googleapis.com/oauth2/v4/token'
    post_data = {'client_id': client_id, 'client_secret': client_secret,
                 'code': 'ThisIsAnInvalidCodeOnlyBeingUsedToTestIfClientAndSecretAreValid',
                 'redirect_uri': 'urn:ietf:wg:oauth:2.0:oob', 'grant_type': 'authorization_code'}
    headers = {'Content-type': 'application/x-www-form-urlencoded',
               'User-Agent': getGYBVersion(' | ')}
    anonhttpc = _createHttpObj()
    _, content = anonhttpc.request(url, 'POST', urlencode(post_data), headers=headers)
    try:
      content = json.loads(content.decode('utf-8'))
    except ValueError:
      print('Unknown error: %s' % content)
      return False
    if not 'error' in content or not 'error_description' in content:
      print('Unknown error: %s' % content)
      return False
    if content['error'] == 'invalid_grant':
      return True
    if content['error_description'] == 'The OAuth client was not found.':
      print('Ooops!!\n\n%s\n\nIs not a valid client ID. Please make sure you are following the directions exactly and that there are no extra spaces in your client ID.' % client_id)
      return False
    if content['error_description'] == 'Unauthorized':
      print('Ooops!!\n\n%s\n\nIs not a valid client secret. Please make sure you are following the directions exactly and that there are no extra spaces in your client secret.' % client_secret)
      return False
    print('Unknown error: %s' % content)
    return False

  console_credentials_url = f'https://console.cloud.google.com/apis/credentials/oauthclient?project={projectId}'
  while True:
    print('''Please go to:

%s

1. Enter "GYB" for "Application name".
2. Leave other fields blank. Click "Save" button.
3. Choose "Desktop app". Enter a desired value for "Name". Click the blue "Create" button.
4. Copy your "client ID" value.
''' % console_credentials_url)
# If you use Firefox to copy the Client ID and Secret, the data has leading and trailing newlines
# The first input will get the leading newline, thus we have to issue another input to get the data
# If the newlines are not present, the data is correctly read with the first input
    client_id = input('Enter your Client ID: ').strip()
    if not client_id:
      client_id = input().strip()
    print('\nNow go back to your browser and copy your client secret.')
    client_secret = input('Enter your Client Secret: ').strip()
    if not client_secret:
      client_secret = input().strip()
    client_valid = _checkClientAndSecret(client_id, client_secret)
    if client_valid:
      break
    print()
  cs_data = '''{
    "installed": {
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "client_id": "%s",
        "client_secret": "%s",
        "project_id": "%s",
        "redirect_uris": ["urn:ietf:wg:oauth:2.0:oob", "http://localhost"],
        "token_uri": "https://accounts.google.com/o/oauth2/token"
    }
}''' % (client_id, client_secret, projectId)
  client_secrets_file = os.path.join(options.config_folder, 'client_secrets.json')
  writeFile(client_secrets_file, cs_data, continueOnError=False)

PROJECTID_PATTERN = re.compile(r'^[a-z][a-z0-9-]{4,28}[a-z0-9]$')
PROJECTID_FORMAT_REQUIRED = '[a-z][a-z0-9-]{4,28}[a-z0-9]'
def _getLoginHintProjects():
  login_hint = options.email
  pfilter = options.gmail_search
  if not pfilter:
    pfilter = 'current'
  elif pfilter.lower() == 'all':
    pfilter = None
  elif pfilter.lower() == 'gyb':
    pfilter = 'id:gyb-project-*'
  elif PROJECTID_PATTERN.match(pfilter):
    pfilter = 'id:{0}'.format(pfilter)
  else:
    print('ERROR: delete-projects action requires --email and a project --search argument')
    sys.exit(3)
  login_hint = getValidateLoginHint(login_hint)
  crm, _ = getCRMService(login_hint)
  client_secrets_file = os.path.join(options.config_folder, 'client_secrets.json')
  if pfilter == 'current':
    cs_data = readFile(client_secrets_file, mode='rb', continueOnError=True, displayError=True, encoding=None)
    if not cs_data:
      systemErrorExit(14, 'Your client secrets file:\n\n%s\n\nis missing. Please recreate the file.' % client_secrets_file)
    try:
      cs_json = json.loads(cs_data)
      projects = [{'projectId': cs_json['installed']['project_id']}]
    except (ValueError, IndexError, KeyError):
      print('The format of your client secrets file:\n\n%s\n\nis incorrect. Please recreate the file.' % client_secrets_file)
  else:
    projects = _getProjects(crm, pfilter)
  return (crm, login_hint, projects)

def systemErrorExit(code=1, error_text='Unknown Error'):
  print('ERROR: %s' % error_text)
  sys.exit(code)

def _getProjects(crm, pfilter):
  return callGAPIpages(crm.projects(), 'list', 'projects', filter=pfilter)

def doDelProjects():
  crm, login_hint, projects = _getLoginHintProjects()
  count = len(projects)
  print('User: {0}, Delete {1} Projects'.format(login_hint, count))
  i = 0
  for project in projects:
    i += 1
    projectId = project['projectId']
    callGAPI(crm.projects(), 'delete', projectId=projectId, soft_errors=True)
    print('  Project: {0} Deleted ({1}/{2})'.format(projectId, i, count))

def setProjectConsentScreen(httpObj, projectId, login_hint):
    print('Setting project consent screen...')
    iap = buildGAPIObject('iap', httpObj)
    body = {'applicationTitle': 'GYB', 'supportEmail': login_hint}
    throw_reasons = ['badRequest', '400', 400]
    try:
        callGAPI(iap.projects().brands(),
                  'create',
                  parent=f'projects/{projectId}',
                  body=body,
                  throw_reasons=throw_reasons)
    except googleapiclient.errors.HttpError:
        pass

def doCreateProject():
  service_account_file = os.path.join(options.config_folder, 'oauth2service.json')
  client_secrets_file = os.path.join(options.config_folder, 'client_secrets.json')
  for a_file in [service_account_file, client_secrets_file]:
    if os.path.exists(a_file):
      print('File %s already exists. Please delete or rename it before attempting to create another project.' % a_file)
      sys.exit(5)
  login_hint = options.email
  login_domain = login_hint[login_hint.find('@')+1:]
  crm, httpc = getCRMService(login_hint)
  project_id = 'gyb-project'
  for i in range(3):
    project_id += '-%s' % ''.join(random.choice(string.digits + string.ascii_lowercase) for i in range(3))
  project_name = 'project:%s' % project_id
  body = {'projectId': project_id, 'name': 'Got Your Back Project'}
  while True:
    create_again = False
    print('Creating project "%s"...' % body['name'])
    create_operation = callGAPI(crm.projects(), 'create',
                                body=body)
    operation_name = create_operation['name']
    time.sleep(5) # Google recommends always waiting at least 5 seconds
    for i in range(1, 5):
      print('Checking project status...')
      status = callGAPI(crm.operations(), 'get',
                        name=operation_name)
      if 'error' in status:
        if status['error'].get('message', '') == 'No permission to create project in organization':
          print('Hmm... Looks like you have no rights to your Google Cloud Organization.')
          print('Attempting to fix that...')
          getorg = callGAPI(crm.organizations(), 'search',
                            body={'filter': 'domain:%s' % login_domain})
          try:
            organization = getorg['organizations'][0]['name']
            print('Your organization name is %s' % organization)
          except (KeyError, IndexError):
            print('you have no rights to create projects for your organization and you don\'t seem to be a super admin! Sorry, there\'s nothing more I can do.')
            sys.exit(3)
          org_policy = callGAPI(crm.organizations(), 'getIamPolicy',
                                resource=organization, body={})
          if 'bindings' not in org_policy:
            org_policy['bindings'] = []
            print('Looks like no one has rights to your Google Cloud Organization. Attempting to give you create rights...')
          else:
            print('The following rights seem to exist:')
            for a_policy in org_policy['bindings']:
              if 'role' in a_policy:
                print(' Role: %s' % a_policy['role'])
              if 'members' in a_policy:
                print(' Members:')
                for member in a_policy['members']:
                  print('  %s' % member)
              print
          my_role = 'roles/resourcemanager.projectCreator'
          print('Giving %s the role of %s...' % (login_hint, my_role))
          org_policy['bindings'].append({'role': my_role, 'members': ['user:%s' % login_hint]})
          callGAPI(crm.organizations(), 'setIamPolicy',
                   resource=organization, body={'policy': org_policy})
          create_again = True
          break
        try:
          if status['error']['details'][0]['violations'][0]['description'] == 'Callers must accept Terms of Service':
            print('''Please go to:
https://console.cloud.google.com/start
and accept the Terms of Service (ToS). As soon as you've accepted the ToS popup, you can return here and press enter.''')
            input()
            create_again = True
            break
        except (IndexError, KeyError):
          pass
        print(status)
        sys.exit(1)
      if status.get('done', False):
        break
      sleep_time = i ** 2
      print('Project still being created. Sleeping %s seconds' % sleep_time)
      time.sleep(sleep_time)
    if create_again:
      continue
    if not status.get('done', False):
      print('Failed to create project: %s' % status)
      sys.exit(1)
    elif 'error' in status:
      print(status['error'])
      sys.exit(2)
    break
  enableProjectAPIs(project_id, False, httpc)
  iam = build(
          'iam',
          'v1',
          http=httpc,
          cache_discovery=False,
          static_discovery=False,
          discoveryServiceUrl=V2_DISCOVERY_URI,
          num_retries=10)
  print('Creating Service Account')
  sa_body = {
             'accountId': project_id,
             'serviceAccount': {
               'displayName': 'GYB Project Service Account'
             }
            }
  service_account = callGAPI(iam.projects().serviceAccounts(), 'create',
                             name='projects/%s' % project_id,
                             body=sa_body)
  key_body = {
              'privateKeyType': 'TYPE_GOOGLE_CREDENTIALS_FILE',
              'keyAlgorithm': 'KEY_ALG_RSA_2048'
             }
  key = callGAPI(iam.projects().serviceAccounts().keys(), 'create',
                 name=service_account['name'], body=key_body, retry_reasons=[404])
  oauth2service_data = base64.b64decode(key['privateKeyData'])
  writeFile(service_account_file, oauth2service_data, continueOnError=False)
  setProjectConsentScreen(httpc, project_id, login_hint)
  _createClientSecretsOauth2service(project_id)
  print('That\'s it! Your GYB Project is created and ready to use.')

API_SCOPE_MAPPING = {
  'email': ['https://www.googleapis.com/auth/userinfo.email'],
  'drive': ['https://www.googleapis.com/auth/drive.appdata',],
  'gmail': ['https://mail.google.com/',],
  'groupsmigration': ['https://www.googleapis.com/auth/apps.groups.migration',],
}

MESSAGE_INSTRUCTIONS_OAUTH2SERVICE_JSON = 'Please run\n\ngyb --action create-project\ngyb --action check-service-account\n\nto create and configure a service account.'
def getSvcAcctCredentials(scopes, act_as):
  try:
    json_string = readFile(os.path.join(options.config_folder, 'oauth2service.json'), continueOnError=True, displayError=True)
    if not json_string:
      print(MESSAGE_INSTRUCTIONS_OAUTH2SERVICE_JSON)
      systemErrorExit(6, None)
    sa_info = json.loads(json_string)
    credentials = google.oauth2.service_account.Credentials.from_service_account_info(sa_info)
    credentials = credentials.with_scopes(scopes)
    credentials = credentials.with_subject(act_as)
    request = google_auth_httplib2.Request(_createHttpObj())
    credentials.refresh(request)
    return credentials
  except (ValueError, KeyError):
    print(MESSAGE_INSTRUCTIONS_OAUTH2SERVICE_JSON)
    systemErrorExit(6, 'oauth2service.json is invalid.')

def getSvcAccountClientId():
  try:
    json_string = readFile(os.path.join(options.config_folder, 'oauth2service.json'), continueOnError=True, displayError=True)
    if not json_string:
      print(MESSAGE_INSTRUCTIONS_OAUTH2SERVICE_JSON)
      systemErrorExit(6, None)
    sa_info = json.loads(json_string)
    client_id = sa_info.get('client_id')
    if not client_id:
      print(MESSAGE_INSTRUCTIONS_OAUTH2SERVICE_JSON)
      systemErrorExit(6, None)
    return client_id
  except (ValueError, KeyError):
    print(MESSAGE_INSTRUCTIONS_OAUTH2SERVICE_JSON)
    systemErrorExit(6, 'oauth2service.json is invalid.')

def doCheckServiceAccount():
  print(f'Checking service account DwD for {options.email}...')
  all_scopes = []
  for _, scopes in API_SCOPE_MAPPING.items():
    for scope in scopes:
      if scope not in all_scopes:
        all_scopes.append(scope)
  all_scopes.sort()
  all_scopes_pass = True
  client_id = getSvcAccountClientId()
  oa2 = buildGAPIObject('oauth2', httpc=_createHttpObj())
  for scope in all_scopes:
    try:
      credentials = getSvcAcctCredentials([scope, 'https://www.googleapis.com/auth/userinfo.email'], options.email)
      granted_scopes = callGAPI(oa2, 'tokeninfo', access_token=credentials.token)
      if scope in granted_scopes['scope'].split(' ') and \
         granted_scopes.get('email', '').lower() == options.email.lower():
        result = 'PASS'
      else:
        result = 'FAIL'
        all_scopes_pass = False
    except httplib2.ServerNotFoundError as e:
      print(e)
      sys.exit(4)
    except google.auth.exceptions.RefreshError:
      result = 'FAIL'
      all_scopes_pass = False
    print(' Scope: {0:60} {1}'.format(scope, result))
  if all_scopes_pass:
    print('\nAll scopes passed!\nService account %s is fully authorized.' % client_id)
    return
  user_domain = options.email[options.email.find('@')+1:]
  long_url = ('https://admin.google.com/ac/owl/domainwidedelegation'
                    f'?clientScopeToAdd={",".join(all_scopes)}'
                    f'&clientIdToAdd={client_id}&overwriteClientId=true')
  short_url = shorten_url(long_url)
  scopes_failed = f'''
Some scopes failed! To authorize them, please go to:

  {short_url}

You will be redirected to the Google Workspace admin console. The Client Name and API
Scopes fields will be pre-populated. Please click Authorize to allow these
scopes access. After authorizing it may take some time for this test to pass so
go grab a cup of coffee and then try this command again.
'''
  print(scopes_failed)
  sys.exit(3)

def message_is_backed_up(message_num, sqlcur, sqlconn, backup_folder):
    try:
      sqlcur.execute('''
         SELECT message_filename FROM uids NATURAL JOIN messages
                where uid = ?''', ((message_num),))
    except sqlite3.OperationalError as e:
      if e.message == 'no such table: messages':
        print("\n\nError: your backup database file appears to be corrupted.")
      else:
        print("SQL error:%s" % e)
      sys.exit(8)
    sqlresults = sqlcur.fetchall()
    for x in sqlresults:
      filename = x[0]
      try:
        info = os.stat(os.path.join(backup_folder, filename))
      except FileNotFoundError:
        continue
      if stat.S_ISREG(info.st_mode) and info.st_size:
        return True
    return False

def get_db_settings(sqlcur):
  try:
    sqlcur.execute('SELECT name, value FROM settings')
    db_settings = dict(sqlcur) 
    return db_settings
  except sqlite3.OperationalError as e:
    if e.message == 'no such table: settings':
      print("\n\nSorry, this version of GYB requires version %s of the \
database schema. Your backup folder database does not have a version."
 % (__db_schema_version__))
      sys.exit(6)
    else: 
      print("%s" % e)

def check_db_settings(db_settings, action, user_email_address):
  if (db_settings['db_version'] < __db_schema_min_version__  or
      db_settings['db_version'] > __db_schema_version__):
    print("\n\nSorry, this backup folder was created with version %s of the \
database schema while GYB %s requires version %s - %s for restores"
% (db_settings['db_version'], __version__, __db_schema_min_version__,
__db_schema_version__))
    sys.exit(4)

  # Only restores are allowed to use a backup folder started with another
  # account (can't allow 2 Google Accounts to backup/estimate from same folder)
  if action not in ['restore', 'restore-group', 'restore-mbox']:
    if user_email_address.lower() != db_settings['email_address'].lower():
      print("\n\nSorry, this backup folder should only be used with the %s \
account that it was created with for incremental backups. You specified the\
 %s account" % (db_settings['email_address'], user_email_address))
      sys.exit(5)

def convertDB(sqlconn, uidvalidity, oldversion):
  print("Converting database")
  try:
    with sqlconn:
      if oldversion < '3':
        # Convert to schema 3
        sqlconn.executescript('''
          BEGIN;
          CREATE TABLE uids 
              (message_num INTEGER, uid INTEGER PRIMARY KEY); 
          INSERT INTO uids (uid, message_num) 
               SELECT message_num as uid, message_num FROM messages;
          CREATE INDEX labelidx ON labels (message_num);
          CREATE INDEX flagidx ON flags (message_num);
        ''')
      if oldversion < '4':
        # Convert to schema 4
        sqlconn.execute('''
          ALTER TABLE messages ADD COLUMN rfc822_msgid TEXT;
        ''')
      if oldversion < '5':
        # Convert to schema 5
        sqlconn.executescript('''
          DROP INDEX labelidx;
          DROP INDEX flagidx;
          CREATE UNIQUE INDEX labelidx ON labels (message_num, label);
          CREATE UNIQUE INDEX flagidx ON flags (message_num, flag);
        ''')
      if oldversion < '6':
        # Convert to schema 6
        getMessageIDs(sqlconn, options.local_folder)
        rebuildUIDTable(sqlconn)
      sqlconn.executemany('REPLACE INTO settings (name, value) VALUES (?,?)',
                        (('uidvalidity',uidvalidity), 
                         ('db_version', __db_schema_version__)) )   
      sqlconn.commit()
  except sqlite3.OperationalError as e:
      print("Conversion error: %s" % e.message)

  print("GYB database converted to version %s" % __db_schema_version__)

def getMessageIDs (sqlconn, backup_folder):   
  sqlcur = sqlconn.cursor()
  header_parser = email.parser.HeaderParser()
  for message_num, filename in sqlconn.execute('''
               SELECT message_num, message_filename FROM messages 
                      WHERE rfc822_msgid IS NULL'''):
    message_full_filename = os.path.join(backup_folder, filename)
    if os.path.isfile(message_full_filename):
      with open(message_full_filename, 'r') as f:
        msgid = header_parser.parse(f, True).get('message-id') or '<DummyMsgID>'
      sqlcur.execute(
          'UPDATE messages SET rfc822_msgid = ? WHERE message_num = ?',
                     (msgid, message_num))
  sqlconn.commit()
 
def rebuildUIDTable(sqlconn):
  pass

suffixes = ['b', 'kb', 'mb', 'gb', 'tb', 'pb']
def humansize(myobject):
  if isinstance(myobject, (str, bytes)):
    nbytes = os.stat(myobject).st_size
  else:
    nbytes = myobject
  if nbytes == 0: return '0 B'
  i = 0
  while nbytes >= 1024 and i < len(suffixes)-1:
    nbytes /= 1024.
    i += 1
  f = ('%.2f' % nbytes).rstrip('0').rstrip('.')
  return '%s%s' % (f, suffixes[i])

def doesTokenMatchEmail():
  auth_as = options.use_admin if options.use_admin else options.email
  oa2 = buildGAPIObject('oauth2')
  user_info = callGAPI(oa2.userinfo(), 'get',
    fields='email')
  if user_info['email'].lower() == auth_as.lower():
    return True
  print("Error: you did not authorize the OAuth token in the browser with the \
%s Google Account. Please make sure you are logged in to the correct account \
when authorizing the token in the browser." % auth_as)
  cfgFile = os.path.join(options.config_folder, '%s.cfg' % auth_as)
  os.remove(cfgFile)
  return False

def rewrite_line(mystring):
  if not options.debug:
    print(' ' * 80, end='\r')
  else:
    print()
  print(mystring, end='\r')

def ensure_integrity_table(conn):
  # A version setting alone does not establish that the message index exists.
  conn.execute('SELECT message_num, message_filename FROM messages LIMIT 0')
  conn.execute('''CREATE TABLE IF NOT EXISTS message_integrity (
      message_num INTEGER PRIMARY KEY,
      gmail_sha256 TEXT,
      gmail_size_estimate INTEGER,
      original_size INTEGER,
      confidence INTEGER NOT NULL DEFAULT 0,
      verified_at TIMESTAMP)''')
  # IF NOT EXISTS also succeeds for an unrelated table with the same name.
  columns = {row[1]: row[5] for row in conn.execute('PRAGMA table_info(message_integrity)')}
  required = {'gmail_sha256', 'gmail_size_estimate', 'original_size', 'confidence', 'verified_at'}
  primary_key = {name for name, pk in columns.items() if pk}
  if not required.issubset(columns) or primary_key != {'message_num'}:
    raise sqlite3.DatabaseError('Incompatible message_integrity table')


def file_sha256(path, expected_size):
  digest = hashlib.sha256()
  bytes_read = 0
  with open(path, 'rb') as source:
    for block in iter(lambda: source.read(1024 * 1024), b''):
      bytes_read += len(block)
      digest.update(block)
  if bytes_read != expected_size:
    raise OSError(f'Expected to read {expected_size} bytes, read {bytes_read}')
  return digest.hexdigest()


def check_local_message(folder, filename, reference=None, estimate=None, original_size=None):
  if not isinstance(filename, str) or not filename or '\x00' in filename:
    return 0, 'invalid message filename'
  relative = Path(filename)
  if relative.is_absolute() or '..' in relative.parts:
    return 0, 'invalid relative message filename'
  path = folder / relative
  try:
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
      return -1, 'not a regular file'
    size = info.st_size
    if not size:
      return -1, 'empty file'
    has_exact_size = isinstance(original_size, int) and original_size >= 0
    if has_exact_size and size != original_size:
      return -1, f'exact size mismatch (expected {original_size}, found {size})'
    if reference is not None:
      if not isinstance(reference, str) or not re.fullmatch('[0-9a-fA-F]{64}', reference):
        return 0, 'invalid stored SHA-256'
      if file_sha256(path, size) != reference.lower():
        return -1, 'SHA-256 mismatch'
      return 3, None
    if original_size is not None and not has_exact_size:
      return 0, 'invalid stored original size'
    if isinstance(estimate, int) and estimate > 0 and abs(size - estimate) * 100 <= estimate:
      return 2, None
    return 1, None
  except (FileNotFoundError, NotADirectoryError):
    return -1, 'missing file'
  except OSError as exc:
    return 0, str(exc)


def record_confidence(conn, num, score):
  conn.execute('''INSERT INTO message_integrity (message_num, confidence, verified_at)
                  VALUES (?, ?, CURRENT_TIMESTAMP)
                  ON CONFLICT(message_num) DO UPDATE SET
                    confidence=excluded.confidence, verified_at=excluded.verified_at''',
               (num, score))


def check_integrity_version(conn):
  version = conn.execute("SELECT value FROM settings WHERE name='db_version'").fetchone()
  if version != (__db_schema_version__,):
    sys.exit('Unsupported backup database version')


def verify_local(folder):
  db = Path(folder, 'msg-db.sqlite').absolute()
  counts = dict.fromkeys(range(-1, 4), 0)
  # mode=rw prevents creating a database when the folder is wrong.
  with closing(sqlite3.connect(db.as_uri() + '?mode=rw', uri=True)) as conn, conn:
    # sqlite3 does not implicitly begin a transaction for CREATE TABLE.
    # Include migration in the scan and prevent concurrent reference changes.
    if not conn.in_transaction:
      conn.execute('BEGIN IMMEDIATE')
    check_integrity_version(conn)
    ensure_integrity_table(conn)
    # Only iterate the read-only index. Each lookup finishes before we update its row.
    for num, filename in conn.execute('SELECT message_num, message_filename FROM messages'):
      evidence = conn.execute('''SELECT gmail_sha256, gmail_size_estimate, original_size
                                 FROM message_integrity WHERE message_num=?''', (num,)).fetchone()
      score, reason = check_local_message(db.parent, filename, *(evidence or ()))
      counts[score] += 1
      if reason:
        print(f'Message {num} ({filename}), confidence {score}: {reason}')
      record_confidence(conn, num, score)
  for score, count in counts.items():
    print(f'Confidence {score}: {count}')
  if counts[-1] or counts[0]:
    sys.exit(1)


PENDING_DIR = 'pending-repairs'
QUARANTINE_DIR = 'quarantine'


def has_table(conn, name):
  return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def record_pending(num, uid, filename, pending, local_hash, digest, size, reference, reference_size):
  # Also keep historical references if automatic missing/empty recovery installed
  # different Gmail bytes. There is no staged file to approve in that case.
  sqlcur.execute('''CREATE TABLE IF NOT EXISTS pending_repairs (
      message_num INTEGER NOT NULL, uid TEXT NOT NULL, message_filename TEXT NOT NULL,
      pending_filename TEXT, local_sha256 TEXT,
      gmail_sha256 TEXT NOT NULL, gmail_size INTEGER NOT NULL,
      reference_sha256 TEXT NOT NULL, reference_size INTEGER, reference_estimate INTEGER,
      PRIMARY KEY (message_num, reference_sha256, gmail_sha256))''')
  sqlcur.execute('''INSERT INTO pending_repairs
                    (message_num, uid, message_filename, pending_filename, local_sha256,
                     gmail_sha256, gmail_size, reference_sha256, reference_size, reference_estimate)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?,
                            (SELECT gmail_size_estimate FROM message_integrity WHERE message_num=?))
                    ON CONFLICT(message_num, reference_sha256, gmail_sha256) DO UPDATE SET
                      pending_filename=excluded.pending_filename,
                      local_sha256=excluded.local_sha256, message_filename=excluded.message_filename,
                      reference_estimate=excluded.reference_estimate
                    WHERE excluded.pending_filename IS NOT NULL''',
                 (num, uid, filename, pending, local_hash, digest, size, reference, reference_size, num))
  kind = 'Reference conflict' if reference.lower() != digest else 'Pending repair'
  print(f'\n{kind} for Gmail ID {uid} (message {num}). Review with integrity-report.')


def pending_rows(conn, uid=None):
  if not has_table(conn, 'pending_repairs'):
    return []
  cur = conn.cursor()
  cur.row_factory = sqlite3.Row
  query = '''SELECT message_num, uid, message_filename, pending_filename, local_sha256,
                    gmail_sha256, gmail_size, reference_sha256, reference_size, reference_estimate,
                    lower(reference_sha256) != gmail_sha256 AS conflict
             FROM pending_repairs'''
  if uid is not None:
    return cur.execute(query + ' WHERE uid=?', (uid,)).fetchall()
  return cur.execute(query + ' ORDER BY message_num').fetchall()


def retire_recovered_copy(num, uid, digest):
  # A separate recovery (including a manual one) can make a pending repair
  # obsolete. Leave the staged file alone outside an approved repair.
  for row in pending_rows(sqlconn, uid):
    if row['message_num'] == num and not row['conflict'] and row['gmail_sha256'] == digest:
      sqlcur.execute('''DELETE FROM pending_repairs WHERE message_num=? AND uid=?
                        AND reference_sha256=? AND gmail_sha256=?''',
                     (num, uid, row['reference_sha256'], digest))
      print(f"\n{uid} already recovered. Retained staged file {row['pending_filename']}")


def confidence_counts(conn):
  total, = conn.execute('SELECT count(*) FROM messages').fetchone()
  counts = {0: total}
  if has_table(conn, 'message_integrity'):
    counts = dict(conn.execute('''SELECT coalesce(confidence, 0), count(*)
                                  FROM messages LEFT JOIN message_integrity USING (message_num)
                                  GROUP BY coalesce(confidence, 0)'''))
  return total, counts


def report_confidence(total, counts):
  print(f'Total messages: {total}')
  for score in range(-1, 4):
    count = counts.get(score, 0)
    percent = 100 * count / total if total else 0
    print(f'Confidence {score}: {count} ({percent:.2f}%)')


def integrity_report(folder):
  db = Path(folder, 'msg-db.sqlite').absolute()
  with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
    if not conn.in_transaction:
      conn.execute('BEGIN')
    check_integrity_version(conn)
    print('Last recorded verification only. Current files have not been checked.')
    report_confidence(*confidence_counts(conn))
    rows = pending_rows(conn)
    conflicts = sum(row['conflict'] for row in rows)
    print(f'Pending repairs: {len(rows) - conflicts}\nConflicts: {conflicts}')
    for row in rows:
      kind = 'Conflict' if row['conflict'] else 'Pending repair'
      print(f"{kind} for Gmail ID {row['uid']} (message {row['message_num']})")
      print(f"  Original: {row['message_filename']}")
      if row['pending_filename']:
        print(f"  Local SHA-256 at staging: {row['local_sha256'] or 'unavailable'}")
        print(f"  Pending: {row['pending_filename']}")
      else:
        print('  Automatic missing/empty recovery installed the new Gmail copy.')
      if row['conflict']:
        length = f" ({row['reference_size']} bytes)" if row['reference_size'] is not None else ''
        print(f"  Prior Gmail SHA-256: {row['reference_sha256']}{length}")
      print(f"  Download SHA-256: {row['gmail_sha256']} ({row['gmail_size']} bytes)")


def backup_file(folder, name, pending_num=None):
  """Return a safe path and its size (None for non-regular files)."""
  if not isinstance(name, str) or not name or '\x00' in name or '\\' in name:
    raise ValueError('Unsafe filename')
  relative = Path(name)
  if relative.anchor or '..' in relative.parts or not relative.parts:
    raise ValueError('Unsafe relative path')
  if pending_num is not None:
    if relative.parent != Path(PENDING_DIR) or not re.fullmatch(
        rf'{pending_num}-[a-zA-Z0-9_-]+\.pending', relative.name):
      raise ValueError('Unsafe pending path')
  elif relative.parts[0] in (PENDING_DIR, QUARANTINE_DIR) or relative.suffix.lower() != '.eml':
    raise ValueError('Unsafe message path')
  path = folder / relative
  if path.resolve() != path:
    raise ValueError(f'Unsafe symlink in {name}')
  info = path.lstat()
  return path, info.st_size if stat.S_ISREG(info.st_mode) else None


def repair_directory(folder, name):
  directory = folder / name
  directory.mkdir(mode=0o700, exist_ok=True)
  if not stat.S_ISDIR(directory.lstat().st_mode):
    raise ValueError(f'Unsafe directory: {name}')
  return directory


def checked_pending(folder, row):
  path, size = backup_file(folder, row['pending_filename'], row['message_num'])
  if not size or size != row['gmail_size'] or file_sha256(path, size) != row['gmail_sha256']:
    raise ValueError('Pending file differs from Gmail evidence')
  return path


def sync_directory(directory):
  if hasattr(os, 'O_DIRECTORY'):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
      os.fsync(fd)
    finally:
      os.close(fd)


def verified_temp(directory, source, size, digest, prefix='.gyb-', suffix=''):
  """Write decoded Gmail bytes or stream a local copy into a new private file."""
  temp = tempfile.NamedTemporaryFile(dir=directory, prefix=prefix, suffix=suffix, delete=False)
  try:
    with temp:
      if isinstance(source, Path):
        with source.open('rb') as src:
          shutil.copyfileobj(src, temp, length=1024 * 1024)
      elif temp.write(source) != size:
        raise OSError('Incomplete message write')
      temp.flush()
      os.fsync(temp.fileno())
    if digest is not None and file_sha256(temp.name, size) != digest:
      raise OSError(f'File verification failed for {temp.name}')
    return Path(temp.name)
  except BaseException:
    os.unlink(temp.name)
    raise


def file_identity(path):
  info = path.lstat()
  return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


JOURNAL_GUIDANCE = ('Stop all backup jobs and preserve the database and its sidecar files. '
                    'Do not delete any logs or journals. On a writable local backup, run '
                    'verify-local to let SQLite recover, then retry. This updates verification scores.')


def repair_connection(folder, readonly):
  db = folder / 'msg-db.sqlite'
  if db.is_symlink() or not db.is_file():
    sys.exit('Missing or unsafe backup database path')
  mode = 'ro' if readonly else 'rw'
  if readonly:
    # Even mode=ro can create -wal and -shm for a WAL-mode database. Use
    # immutable only for an idle WAL database with no log to replay.
    try:
      with db.open('rb') as source:
        wal_mode = source.read(20)[18:20] == b'\x02\x02'
      if wal_mode:
        try:
          if Path(str(db) + '-wal').lstat().st_size:
            sys.exit('Cannot review safely with a nonempty SQLite WAL. ' + JOURNAL_GUIDANCE)
        except FileNotFoundError:
          pass
        mode += '&immutable=1'
    except OSError as exc:
      sys.exit(f'Cannot read backup database: {exc}')
  return closing(sqlite3.connect(db.as_uri() + '?mode=' + mode, uri=True))


def repair_candidates(conn):
  """Keep one proposal per Gmail ID. None marks a conflict or multiple versions."""
  by_uid = {}
  for row in pending_rows(conn):
    uid = row['uid']
    by_uid[uid] = None if uid in by_uid or row['conflict'] else row
  return by_uid


def health_report(folder):
  try:
    folder = Path(folder).absolute()
    excluded = {PENDING_DIR, QUARANTINE_DIR, gyb_health.SNAPSHOTS}
    # Keep both filesystem passes outside the transaction so a backup can commit.
    indexed, scan_errors = gyb_health.scan_folder(folder, excluded)
    with gyb_health.backup_connection(folder) as conn:
      gyb_health.check_database(conn, __db_schema_version__)
      total, counts = confidence_counts(conn)
      candidates = repair_candidates(conn)
      filenames = [name for name, in conn.execute('SELECT message_filename FROM messages')]

    print('SQLite database: OK')
    print('Last recorded confidence (historical)')
    report_confidence(total, counts)
    failed = counts.get(-1, 0)
    print(f'Messages that failed their last recorded verification: {failed}')
    if failed:
      print('Run verify-local to recheck these messages and update the recorded scores.')
    conflicts = sum(row is None for row in candidates.values())
    print(f'Pending repairs: {len(candidates) - conflicts}\nConflicts: {conflicts}')
    problems, incomplete = gyb_health.check_files(folder, filenames, excluded, indexed, scan_errors)
  except (sqlite3.Error, OSError, ValueError, KeyboardInterrupt, MemoryError) as exc:
    # Extended SQLite result codes have the primary result in the low byte.
    code = getattr(exc, 'sqlite_errorcode', 0) & 255
    if isinstance(exc, gyb_health.CorruptDatabase) or code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
      print(f'SQLite database: corrupt ({exc})')
      print('Overall backup health: PROBLEMS')
      sys.exit(1)
    print(f'Health check incomplete: {str(exc) or type(exc).__name__}', file=sys.stderr)
    incomplete = True
  if incomplete:
    print('Overall backup health: INCOMPLETE')
    sys.exit(2)
  if problems or candidates or failed:
    print('Overall backup health: PROBLEMS')
    sys.exit(1)
  print('Overall backup health: HEALTHY')


@dataclass
class RepairFile:
  path: Path
  size: int
  digest: str
  identity: tuple

  def matches_download(self, row):
    return self.size > 0 and (self.size, self.digest) == (row['gmail_size'], row['gmail_sha256'])


def inspect_repair_file(folder, name, pending_num=None):
  if pending_num is not None and not isinstance(pending_num, int):
    raise ValueError('Invalid pending message number')
  path, size = backup_file(folder, name, pending_num)
  if size is None:
    raise ValueError('Not a regular file')
  before = file_identity(path)
  digest = file_sha256(path, size)
  if file_identity(path) != before:
    raise ValueError('File changed during inspection')
  return RepairFile(path, size, digest, before)


@dataclass
class RepairCheck:
  original: Optional[RepairFile]
  staged: Optional[RepairFile]
  evidence_valid: bool
  reasons: list


def check_repair(conn, folder, row):
  """Inspect both files even if one fails, so review can explain the decision."""
  num = row['message_num']
  evidence = conn.execute('''SELECT message_num, message_filename, gmail_sha256, original_size,
                                    gmail_size_estimate
                             FROM uids JOIN messages USING (message_num)
                             JOIN message_integrity USING (message_num) WHERE uid=?''',
                          (row['uid'],)).fetchone()
  snapshot = (num, row['message_filename'], row['reference_sha256'], row['reference_size'],
              row['reference_estimate'])
  reasons = []
  if evidence != snapshot:
    reasons.append('Message or Gmail evidence changed since staging')
  if not row['conflict'] and row['gmail_size'] != row['reference_size']:
    reasons.append('Gmail size differs from the recorded reference')

  original = staged = None
  try:
    original = inspect_repair_file(folder, row['message_filename'])
    if not original.size or original.digest != row['local_sha256']:
      reasons.append('Original changed since staging' if row['local_sha256']
                     else 'No original hash at staging')
  except (OSError, ValueError, RuntimeError) as exc:
    reasons.append(f'Original unavailable: {exc}')
  if not row['pending_filename']:
    reasons.append('No staged file')
  else:
    try:
      staged = inspect_repair_file(folder, row['pending_filename'], num)
      if not staged.matches_download(row):
        reasons.append('Pending file differs from Gmail evidence')
    except (OSError, ValueError, RuntimeError) as exc:
      reasons.append(f'Pending file unavailable: {exc}')

  # Test directory access without creating any files, even in a preview.
  if original and not os.access(original.path.parent, os.W_OK | os.X_OK):
    reasons.append(f'Message directory is not writable: {original.path.parent}')
  quarantine = folder / QUARANTINE_DIR
  try:
    if not stat.S_ISDIR(quarantine.lstat().st_mode):
      reasons.append('Unsafe quarantine directory')
    elif not os.access(quarantine, os.W_OK | os.X_OK):
      reasons.append(f'Quarantine directory is not writable: {quarantine}')
  except FileNotFoundError:
    if not os.access(folder, os.W_OK | os.X_OK):
      reasons.append(f'Cannot create quarantine. Backup directory is not writable: {folder}')
  except OSError as exc:
    reasons.append(f'Cannot inspect quarantine: {exc}')
  return RepairCheck(original, staged, evidence == snapshot, reasons)


def review_detail(conn, folder, row, conflict):
  check = check_repair(conn, folder, row)
  print(f"Gmail ID {brief(row['uid'])} (message {row['message_num']})")
  for label, name, info in [('Original', row['message_filename'], check.original),
                            ('Staged', row['pending_filename'], check.staged)]:
    print(f"  {label}: {brief(name, 512) if name else 'none'}")
    if info:
      print(f'    {info.size} bytes, SHA-256 {info.digest}')
  if not check.staged or not check.staged.matches_download(row):
    print(f"  Expected download: {row['gmail_size']} bytes, SHA-256 {brief(row['gmail_sha256'])}")
  else:
    print('  Staged size and SHA-256 match the recorded Gmail download')
  if row['conflict']:
    print(f"  Historical Gmail SHA-256: {brief(row['reference_sha256'])}")
  print('  Recorded Gmail evidence:', 'unchanged' if check.evidence_valid else 'changed or missing')
  changed = 'unknown'
  if check.original and row['local_sha256']:
    changed = 'yes' if check.original.digest != row['local_sha256'] else 'no'
  print('  Original changed since staging:', changed)
  if changed != 'no' and row['local_sha256']:
    print(f"  Original SHA-256 at staging: {brief(row['local_sha256'])}")
  if conflict:
    check.reasons.insert(0, 'Unresolved reference conflict')
  if check.reasons:
    print('  Refused:', '. '.join(brief(reason) for reason in check.reasons))
  else:
    print('  Eligible: original and staged files match their recorded evidence')
  compare_mime(check.original, check.staged)


def repair_review(folder, selected):
  folder = Path(folder).resolve()
  with repair_connection(folder, readonly=True) as conn:
    if not conn.in_transaction:
      conn.execute('BEGIN')
    check_integrity_version(conn)
    if not selected:
      by_uid = repair_candidates(conn)
      conflicts = sum(row is None for row in by_uid.values())
      print(f'Pending repairs: {len(by_uid) - conflicts}\nConflicts: {conflicts}')
      for uid, row in islice(by_uid.items(), 50):
        print(f"{'Conflict' if row is None else 'Pending'}: Gmail ID {brief(uid)}")
      if len(by_uid) > 50:
        print(f'{len(by_uid) - 50} more. See integrity-report for the full list.')
      if by_uid:
        print('Use --repair-message ID to check files and compare contents.')
      return
    missing = False
    for uid in dict.fromkeys(selected):
      rows = pending_rows(conn, uid)
      if not rows:
        print(f'Gmail ID {brief(uid)}: No pending repair')
        missing = True
      for row in rows[:5]:
        review_detail(conn, folder, row, len(rows) > 1 or row['conflict'])
      if len(rows) > 5:
        print(f'{len(rows) - 5} additional versions omitted. See integrity-report.')
    if missing:
      sys.exit(1)


@dataclass
class RepairProgress:
  # These filesystem changes survive a transaction rollback, even at COMMIT.
  saved: Optional[Path] = None
  replaced: bool = False


def install_repair(conn, folder, row, check, progress):
  """Install only after validation within the same write transaction."""
  uid, num = row['uid'], row['message_num']
  pending = check.staged.path
  original, size, before = check.original.path, check.original.size, check.original.identity

  # Copy both sources. Until commit, even interruption after replace leaves
  # the old bytes in quarantine and the verified download in its staged file.
  quarantine = repair_directory(folder, QUARANTINE_DIR)
  temp = verified_temp(original.parent, pending, row['gmail_size'], row['gmail_sha256'])
  try:
    progress.saved = verified_temp(quarantine, original, size, row['local_sha256'], f'{num}-')
    sync_directory(quarantine)
    sync_directory(folder)
    if original.resolve() != original or file_identity(original) != before:
      raise ValueError('Original changed during repair')
    os.replace(temp, original)
    progress.replaced = True
    sync_directory(original.parent)
  finally:
    if temp.exists():
      temp.unlink()
  if file_sha256(original, row['gmail_size']) != row['gmail_sha256']:
    raise OSError('Installed file verification failed')
  record_confidence(conn, num, 3)
  conn.execute('DELETE FROM pending_repairs WHERE message_num=? AND uid=?', (num, uid))
  return pending


def report_repair_failure(uid, exc, progress, dry_run):
  if progress.replaced:
    print(f'Repair {brief(uid)}: file was replaced but the repair was not recorded. '
          f'{brief(exc, 600)}', file=sys.stderr)
  else:
    action = 'Would refuse' if dry_run else 'Cannot repair'
    print(f'{action} {brief(uid)}: {brief(exc, 600)}', file=sys.stderr)
  if progress.saved:
    print(f'Original saved in {progress.saved}', file=sys.stderr)
  if progress.replaced:
    print('Keep the staged and quarantine copies. Run backup --verify-online '
          'with this message in scope to verify the installed file and clear the pending '
          'repair if it matches. Offline repair refuses changed originals.', file=sys.stderr)


def repair_local(folder, selected, repair_all=False, dry_run=False):
  folder = Path(folder).resolve()
  considered = eligible = completed = failed = conflicts = 0
  with repair_connection(folder, readonly=dry_run) as conn:
    check_integrity_version(conn)
    candidates = repair_candidates(conn) if repair_all else dict.fromkeys(selected)
    try:
      for uid, proposal in candidates.items():
        considered += 1
        if repair_all and proposal is None:
          print(f'Skipped {brief(uid)}: Unresolved reference conflict')
          conflicts += 1
          continue
        progress = RepairProgress()
        starting = True
        try:
          with conn:
            # Re-read the proposal under the write lock for every installation.
            if not conn.in_transaction:
              conn.execute('BEGIN' if dry_run else 'BEGIN IMMEDIATE')
            starting = False
            rows = pending_rows(conn, uid)
            if not rows:
              raise ValueError('No pending repair')
            if len(rows) > 1 or rows[0]['conflict']:
              raise ValueError('Unresolved reference conflict')
            row = rows[0]
            if repair_all and row != proposal:
              raise ValueError('Pending repair changed during this batch')
            check = check_repair(conn, folder, row)
            if check.reasons:
              raise ValueError('. '.join(check.reasons))
            eligible += 1
            if dry_run:
              print(f'Would repair {brief(uid)}: original and staged files match their recorded evidence')
              continue
            pending = install_repair(conn, folder, row, check, progress)
        except KeyboardInterrupt:
          if progress.saved:
            print(f'Original saved in {progress.saved}. If the file was replaced, '
                  'keep both copies and run backup --verify-online with this message in scope.',
                  file=sys.stderr)
          raise
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
          failed += 1
          report_repair_failure(uid, exc, progress, dry_run)
          if starting and getattr(exc, 'sqlite_errorname', '') in ('SQLITE_BUSY', 'SQLITE_LOCKED'):
            print('Database locked. Stop other backup jobs and retry.', file=sys.stderr)
            break
          continue
        completed += 1
        print(f'Repaired {brief(uid)}. Original saved in {progress.saved}')
        try:
          pending.unlink()
        except OSError as exc:
          print(f'Could not remove staged copy {pending}: {exc}', file=sys.stderr)
    except KeyboardInterrupt:
      print('Interrupted. No changes made.' if dry_run else 'Interrupted. Check the current message before retrying.')
      raise
    finally:
      if repair_all or dry_run:
        print('Dry run (no changes)' if dry_run else 'Repair summary')
        print(f'Candidates: {considered}  Eligible: {eligible}  Completed: {completed}  '
              f'Refused or failed: {failed}  Skipped conflicts: {conflicts}')
        if considered < len(candidates):
          print(f'{len(candidates) - considered} unprocessed')
        print(f'Quarantine directory for originals: {folder / QUARANTINE_DIR}')
  if failed:
    sys.exit(1)


def initializeDB(sqlconn, email):
  with sqlconn:
    if not sqlconn.in_transaction:
      sqlconn.execute('BEGIN')
    sqlconn.execute('''CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT);''')
    sqlconn.execute('''INSERT INTO settings (name, value) VALUES (?, ?);''',
         ('email_address', email))
    sqlconn.execute('''INSERT INTO settings (name, value) VALUES (?, ?);''',
         ('db_version', __db_schema_version__))
    sqlconn.execute('''CREATE TABLE messages(message_num INTEGER PRIMARY KEY,
                           message_filename TEXT,
                           message_internaldate TIMESTAMP);''')
    sqlconn.execute('''CREATE TABLE labels (message_num INTEGER, label TEXT);''')
    sqlconn.execute('''CREATE TABLE uids (message_num INTEGER, uid TEXT PRIMARY KEY);''')
    sqlconn.execute('''CREATE UNIQUE INDEX labelidx ON labels (message_num, label);''')
    ensure_integrity_table(sqlconn)

def labelIdsToLabels(labelIds):
  global allLabelIds, gmail
  labels = list()
  for labelId in labelIds:
    if labelId not in allLabelIds:
      # refresh allLabelIds from Google
      label_results = callGAPI(gmail.users().labels(), 'list',
        userId='me', fields='labels(name,id,type)')
      allLabelIds = dict()
      for a_label in label_results['labels']:
        if a_label['type'] == 'system':
          allLabelIds[a_label['id']] = a_label['id']
        else:
          allLabelIds[a_label['id']] = a_label['name']
    try:
      labels.append(allLabelIds[labelId])
    except KeyError:
      pass
  return labels

def createLabel(label_name):
  global allLabels
  if label_name in allLabels:
    sys.stderr.write(f'WARNING: refusing to recreate existing label {label_name}\n')
    return
  rewrite_line(f'Creating label {label_name}')
  body = {'labelListVisibility': 'labelShow',
          'messageListVisibility': 'show',
          'name': label_name}
  try:
    label_results = callGAPI(gmail.users().labels(), 'create',
                             body=body, userId='me', fields='id',
                             throw_reasons=['aborted', 409])
    allLabels[label_name] = label_results['id']
  except googleapiclient.errors.HttpError:
    # A previous attempt can have succeeded before its response was lost.
    # Never checkpoint an import without the requested label.
    listed = callGAPI(gmail.users().labels(), 'list', userId='me', fields='labels(name,id)')
    for label in listed.get('labels', []):
      if label.get('name') == label_name and label.get('id'):
        allLabels[label_name] = label['id']
        return
    sys.exit(f"Unable to confirm Gmail label {label_name} after creation conflict")

def labelsToLabelIds(labels):
  global allLabels
  if len(allLabels) < 1: # first fetch of all labels from Google
    label_results = callGAPI(gmail.users().labels(), 'list',
      userId='me', fields='labels(name,id,type)')
    allLabels = dict()
    for a_label in label_results['labels']:
      if a_label['type'] == 'system':
        allLabels[a_label['id']] = a_label['id']
      else:
        allLabels[a_label['name']] = a_label['id']
  labelIds = list()
  for label in labels:
    # convert language system labels to standard
    label = labellang.mappings.get(label.upper(), label)
    if label.upper() in system_labels:
      labelIds.append(label.upper())
      continue
    base_label = label.split('/')[0]
    if base_label.lower() in reserved_labels and base_label not in allLabels.keys():
      label = '_%s' % (label)
    if label not in allLabels.keys():
      createLabel(label)
    labelIds.append(allLabels[label])
    if label.find('/') != -1:
      # make sure to create parent labels for proper nesting
      parent_label = label[:label.rfind('/')]
      while True:
        if not parent_label in allLabels:
          createLabel(parent_label)
        if parent_label.find('/') == -1:
          break
        parent_label = parent_label[:parent_label.rfind('/')]
  return labelIds

def gmail_size_estimate(response):
  """Ignore malformed Gmail int32 estimates without blocking backup or refresh."""
  estimate = response.get('sizeEstimate')
  if type(estimate) is int and 0 <= estimate < 2**31:
    return estimate
  return None


def refresh_message(request_id, response, exception):
  if exception is not None:
    raise exception
  # Gmail omits labelIds for an unlabelled message. Only a successful,
  # ID-checked minimal or raw read may replace this message's labels.
  label_ids = response.get('labelIds', [])
  if not isinstance(label_ids, list) or not all(isinstance(label, str) for label in label_ids):
    raise ValueError(f"Invalid labelIds for {request_id}")
  labels = labelIdsToLabels(label_ids)
  sqlcur.execute('SELECT message_num FROM uids WHERE uid = ?', (request_id,))
  message_num, = sqlcur.fetchone()
  sqlcur.execute('DELETE FROM labels WHERE message_num = ?', (message_num,))
  sqlcur.executemany('INSERT INTO labels (message_num, label) VALUES (?, ?)',
                     ((message_num, label) for label in labels))
  # Capture evidence only. A later offline scan checks it against the local file.
  estimate = gmail_size_estimate(response)
  if estimate and 'CHAT' not in label_ids and 'CHATS' not in label_ids:
    sqlcur.execute('''INSERT INTO message_integrity (message_num, gmail_size_estimate)
                      VALUES (?, ?)
                      ON CONFLICT(message_num) DO UPDATE SET
                        gmail_size_estimate=excluded.gmail_size_estimate
                      WHERE message_integrity.gmail_sha256 IS NULL''', (message_num, estimate))


def executeImportBatch(gmail, requests):
  """Checkpoint only confirmed writes. Never blindly retry an ambiguous import."""
  failed = False
  for key, response, error in gmailBatchResults(gmail, requests, IMPORT_LIMIT, quotaRejected):
    if error is not None or not isinstance(response, dict) or not response.get('id'):
      reason = errorSummary(error) if error is not None else 'missing import result'
      sys.stderr.write(f"\nUnconfirmed Gmail import {key}: {reason}\n")
      failed = True
    else:
      restored_message(key, response, None)
  if failed:
    sys.exit("Check unconfirmed imports in Gmail before resuming to avoid duplicates.")


def restored_message(request_id, response, exception):
  if exception is not None:
    raise exception
  if not response or not response.get('id'):
    sys.exit(f"Missing Gmail import result for {request_id}")
  with sqlconn:
    sqlconn.execute(
      """INSERT OR IGNORE INTO restored_messages (message_num) VALUES (?)""",
      (request_id,))


def purged_message(request_id, response, exception):
  if exception is not None:
    raise exception

def backup_chat(request_id, response, exception):
  if exception is not None:
    raise exception
  labelIds = response.get('labelIds', [])
  labels = labelIdsToLabels(labelIds)
  message_datetime = datetime.datetime.fromtimestamp(int(response['internalDate'])/1000)
  message = MIMEMultipart("alternative")
  html = base64.b64decode(response['payload']['body']['data'], altchars=b'-_', validate=True).decode()
  if not html:
    raise ValueError(f"Empty chat message {request_id}")
  part = MIMEText(html, "html")
  message.attach(part)
  for header in response['payload'].get('headers', []):
    if header['name'] == 'From':
      message['From'] = header['value']
  message['Date'] = format_datetime(message_datetime)
  thread_id = response.get('threadId')
  message['Message-ID'] = make_msgid(domain='gyb-chat-backup')
  if thread_id not in thread_msgid_map:
    # for each thread_id we create a fake msgid and use it for
    # In-Reply-To. The fake msgid isn't the Message-ID for any
    # real message but using it as In-Reply-To on all messages
    # in the thread lets Gmail properly thread the Chat conversation.
    thread_msgid_map[thread_id] = make_msgid(domain='gyb-chat-backup')
  message['In-Reply-To'] = thread_msgid_map[thread_id]
  save_message(response, labels, message.as_string().encode())


def decode_message(response):
  raw = response['raw']
  if not raw:
    raise ValueError(f"Empty raw message {response['id']}")
  content = base64.b64decode(raw, altchars=b'-_', validate=True)
  return content, hashlib.sha256(content).hexdigest()


def record_download(num, response, digest, size, score):
  sqlcur.execute("""INSERT INTO message_integrity
                    (message_num, gmail_sha256, gmail_size_estimate, original_size,
                     confidence, verified_at) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(message_num) DO UPDATE SET
                      gmail_sha256=excluded.gmail_sha256,
                      gmail_size_estimate=excluded.gmail_size_estimate,
                      original_size=excluded.original_size,
                      confidence=excluded.confidence, verified_at=excluded.verified_at""",
                 (num, digest, gmail_size_estimate(response), size, score))


def integrity_for_uid(uid):
  return sqlcur.execute('''SELECT message_num, message_filename, gmail_sha256, original_size,
                                  gmail_size_estimate, confidence,
                                  EXISTS (SELECT 1 FROM labels
                                          WHERE labels.message_num = messages.message_num
                                          AND label IN ('CHAT', 'CHATS'))
                           FROM uids JOIN messages USING (message_num)
                           LEFT JOIN message_integrity USING (message_num) WHERE uid=?''',
                        (uid,)).fetchone()


def plan_online_backup(messages):
  """Keep Gmail order within each priority. Only raw comparisons consume the limit."""
  folder = Path(options.local_folder).resolve()
  backups, existing = [], []
  failures, legacy = [], []
  pending = {}
  for row in pending_rows(sqlconn):
    if row['pending_filename']:
      pending.setdefault(row['message_num'], []).append(row)
  with sqlconn:
    for message in messages:
      uid = message['id']
      info = integrity_for_uid(uid)
      if not info:
        backups.append(uid)
        continue
      num, filename, reference, exact, estimate, score, is_chat = info
      if is_chat:
        # Synthetic chat files cannot be compared to raw Gmail messages.
        existing.append(uid)
        continue
      try:
        _, size = backup_file(folder, filename)
      except FileNotFoundError:
        backups.append(uid)
        continue
      except (OSError, ValueError) as exc:
        print(f'Cannot verify {uid}: {exc}', file=sys.stderr)
        record_confidence(sqlconn, num, 0)
        existing.append(uid)
        continue
      if size == 0:
        backups.append(uid)
        continue
      existing.append(uid)
      if size is None:
        print(f'Integrity failure for Gmail ID {uid} ({filename}): not a regular file', file=sys.stderr)
        record_confidence(sqlconn, num, -1)
        continue
      if reference is not None or (isinstance(exact, int) and exact >= 0 and size != exact):
        score, reason = check_local_message(folder, filename, reference, estimate, exact)
        record_confidence(sqlconn, num, score)
        if score == -1:
          print(f'Integrity failure for Gmail ID {uid} ({filename}): {reason}', file=sys.stderr)
        elif score == 0:
          print(f'Cannot verify {uid}: {reason}', file=sys.stderr)
        if score == 3 and num in pending:
          retire_recovered_copy(num, uid, reference.lower())
        if score != -1:
          continue

      for row in pending.get(num, ()):
        try:
          checked_pending(folder, row)
        except (FileNotFoundError, ValueError):
          continue  # Another staged version may still be valid.
        except OSError as exc:
          print(f'Cannot check pending repair for {uid}: {exc}', file=sys.stderr)
        break  # A valid copy or a temporary access error prevents another download.
      else:
        candidates = failures if score == -1 else legacy
        candidates.append((uid, estimate))
  selected = dict(islice(chain(failures, legacy), options.verify_limit))
  refresh = [uid for uid in existing if uid not in selected]
  return backups, selected, refresh


def verify_message(request_id, response, exception):
  if exception is not None:
    raise exception
  if options.refresh:
    refresh_message(request_id, response, None)
  label_ids = response.get('labelIds', [])
  if 'CHAT' in label_ids or 'CHATS' in label_ids:
    return False
  content, digest = decode_message(response)
  folder = Path(options.local_folder).resolve()
  num, filename, reference, exact, *_ = integrity_for_uid(request_id)
  conflict = reference is not None and reference.lower() != digest
  try:
    path, size = backup_file(folder, filename)
    if not size:
      raise OSError('Original is no longer a nonempty regular file')
    local_hash = file_sha256(path, size)
  except (OSError, ValueError) as exc:
    # A failed comparison is not proof of damage. Keep the new Gmail evidence,
    # but never offer an ordinary repair without a snapshot of the original.
    print(f'Cannot compare {request_id}: {exc}', file=sys.stderr)
    if not conflict:
      record_download(num, response, digest, len(content), 0)
      return
    local_hash = None
  else:
    if not conflict and size == len(content) and local_hash == digest:
      record_download(num, response, digest, len(content), 3)
      return

  directory = repair_directory(folder, PENDING_DIR)
  staged = verified_temp(directory, content, len(content), digest, f'{num}-', '.pending')
  sync_directory(directory)
  sync_directory(folder)
  if conflict:
    record_confidence(sqlconn, num, -1 if local_hash else 0)
  else:
    # The reference belongs to Gmail, even when the file on disk fails it.
    reference, exact = digest, len(content)
    record_download(num, response, digest, exact, -1)
  record_pending(num, request_id, filename, str(staged.relative_to(folder)), local_hash,
                 digest, len(content), reference, exact)


def download_raw_messages(ids, callback, sizes=None):
  """Batch backup and verification reads under the same memory and quota controls."""
  limit = options.memory_limit * 1024 * 1024
  if limit and sizes is None:
    sizes = getSizeOfMessages(ids, gmail)
  completed = batch_size = 0
  batch = {}
  progress = 'backed up' if callback is backup_message else 'compared'
  for uid in ids:
    size = 0
    if limit:
      # No extra minimal request for verification. Isolate unknown-size reads.
      estimate = sizes[uid]
      size = estimate if isinstance(estimate, int) and estimate > 0 else limit
    if batch and (len(batch) >= min(options.batch_size, READ_LIMIT) or
                  (limit and batch_size + size >= limit)):
      completed += executeReadBatch(gmail, batch, callback, sqlconn)
      rewrite_line(f'{progress} {completed} of {len(ids)} messages')
      batch = {}
      batch_size = 0
    batch[uid] = gmail.users().messages().get(userId='me', id=uid, format='raw',
                                             fields='id,labelIds,internalDate,raw,sizeEstimate')
    batch_size += size
  if batch:
    completed += executeReadBatch(gmail, batch, callback, sqlconn)
    rewrite_line(f'{progress} {completed} of {len(ids)} messages')
  print('\n')


def backup_message(request_id, response, exception):
  if exception is not None:
    raise exception
  labelIds = response.get('labelIds', [])
  if 'CHATS' in labelIds or 'CHAT' in labelIds: # skip CHATS
    return False
  content, digest = decode_message(response)
  save_message(response, labelIdsToLabels(labelIds), content, gmail_sha256=digest)


def save_message(response, labels, content, *, gmail_sha256=None):
  """Publish complete files only. The caller commits the per-message transaction."""
  uid = response['id']
  message_time = int(response['internalDate'])/1000
  message_date = time.gmtime(message_time)
  try:
    time_for_sqlite = datetime.datetime.fromtimestamp(message_time)
  except (OSError, OverflowError):
    time_for_sqlite = datetime.datetime.fromtimestamp(86400) # minimal value Win accepts
  filename = os.path.join(str(message_date.tm_year), str(message_date.tm_mon),
                          str(message_date.tm_mday), uid + '.eml')
  destination = os.path.join(options.local_folder, filename)
  directory = os.path.dirname(destination)
  os.makedirs(directory, exist_ok=True)

  # A missing or empty file can still have a UID and a restore checkpoint.
  # Replacing just the UID would leave the old messages row eligible for restore.
  existing = sqlcur.execute(
      '''SELECT message_num, gmail_sha256, original_size FROM uids JOIN messages USING (message_num)
         LEFT JOIN message_integrity USING (message_num) WHERE uid = ?''',
      (uid,)).fetchone()
  if existing:
    message_num = existing[0]
    sqlcur.execute('UPDATE messages SET message_filename = ?, message_internaldate = ? '
                   'WHERE message_num = ?', (filename, time_for_sqlite, message_num))
    sqlcur.execute('DELETE FROM labels WHERE message_num = ?', (message_num,))
  else:
    sqlcur.execute('INSERT INTO messages (message_filename, message_internaldate) VALUES (?, ?)',
                   (filename, time_for_sqlite))
    message_num = sqlcur.lastrowid
    sqlcur.execute('REPLACE INTO uids (message_num, uid) VALUES (?, ?)', (message_num, uid))
  sqlcur.executemany('INSERT INTO labels (message_num, label) VALUES (?, ?)',
                     ((message_num, label) for label in labels))

  # Write beside the target so a short write or interruption cannot leave
  # a partial .eml that the next run would consider already backed up.
  temp = verified_temp(directory, content, len(content), gmail_sha256)
  try:
    if gmail_sha256 is not None:
      if existing and existing[1] is not None and existing[1].lower() != gmail_sha256:
        record_pending(message_num, uid, filename, None, None, gmail_sha256, len(content),
                       existing[1], existing[2])
      elif existing:
        retire_recovered_copy(message_num, uid, gmail_sha256)
      record_download(message_num, response, gmail_sha256, len(content), 3)
    else:
      # Synthetic chat replacements cannot inherit raw Gmail evidence.
      sqlcur.execute('DELETE FROM message_integrity WHERE message_num = ?', (message_num,))
    os.replace(temp, destination)
  except BaseException:
    try:
      temp.unlink()
    except FileNotFoundError:
      pass
    raise


def _createHttpObj(cache=None, timeout=600):
  http_args = {'cache': cache, 'timeout': timeout}
  if 'tls_max_version' in options:
    http_args['tls_maximum_version'] = options.tls_max_version
  if 'tls_min_version' in options:
    http_args['tls_minimum_version'] = options.tls_min_version
  httpc = httplib2.Http(**http_args)
  if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
     os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
    cert, key, _ = get_cert_files()
    httpc.add_certificate(key, cert, "")
  return httpc

def bytes_to_larger(myval):
  myval = int(myval)
  mysize = 'b'
  if myval > 1024:
    myval = myval / 1024
    mysize = 'kb'
  if myval > 1024:
    myval = myval / 1024
    mysize = 'mb'
  if myval > 1024:
    myval = myval / 1024
    mysize = 'gb'
  if myval > 1024:
    myval = myval / 1024
    mysize = 'tb'
  return '%.2f%s' % (myval, mysize)

def getSizeOfMessages(messages, gmail):
  def _estimate_message(request_id, response, exception):
    nonlocal running_size, message_sizes
    if exception is not None:
      raise exception
    else:
      message_size = int(response['sizeEstimate'])
      message_id = response['id']
      running_size += message_size
      message_sizes[message_id] = message_size

  estimate_count = len(messages)
  estimated_messages = 0
  gbatch = {}
  message_sizes = {}
  running_size = 0
  for a_message in messages:
    gbatch[a_message] = gmail.users().messages().get(userId='me',
      id=a_message, format='minimal',
        fields='id,sizeEstimate')
    if len(gbatch) >= min(options.batch_size, READ_LIMIT):
      estimated_messages += executeReadBatch(gmail, gbatch, _estimate_message)
      gbatch = {}
      rewrite_line("Estimated size %s %s/%s messages" %
        (bytes_to_larger(running_size), estimated_messages,
         estimate_count))
  if gbatch:
    estimated_messages += executeReadBatch(gmail, gbatch, _estimate_message)
    rewrite_line("Estimated size %s %s/%s messages" %
      (bytes_to_larger(running_size), estimated_messages,
       estimate_count))
  print('\n')
  return message_sizes

def restore_msg_to_group(gmig, full_message, message_num, sqlconn):
    fstr = BytesIO(full_message)
    media = MediaIoBaseUpload(fstr,
                                                   mimetype='message/rfc822',
                                                   chunksize=-1,
                                                   resumable=True)
    try:
        callGAPI(gmig.archive(), 'insert',
                 groupId=options.email, media_body=media,
                 soft_errors=True)
    except googleapiclient.errors.MediaUploadSizeError as e:
        print('\n ERROR: Message is to large for groups (%smb limit). \
              Skipping...' % max_message_size)
        return
    sqlconn.execute(
         'INSERT OR IGNORE INTO restored_messages (message_num) VALUES (?)',
         (message_num,))
    sqlconn.commit()

def cleanup_from(old_from):
    if not old_from:
        return options.cleanup_from
    parsed_from = list(email.utils.parseaddr(old_from))
    # empty values mean error in parseaddr
    if not parsed_from[0] and not parsed_from[1]:
        return options.cleanup_from
    # no valid email address like:
    # From: Joe Schmo
    # Clean this up to:
    # From: Joe Schmo <gyb-restore@gyb-restore.local
    # so that we don't lose the real name.
    if not parsed_from[1] or parsed_from[1].count('@') != 1:
        parsed_from[1] = 'gyb-restore@gyb-restore.local'
    # Note that parsed_from[0] == None is perfectly acceptable.
    # It means the from header is just an email address.
    # That's what we should land with here also so we don't
    # change it needlessly.
    return email.utils.formataddr(tuple(parsed_from))

def message_hygiene(msg):
    '''Ensure Message-Id, Date and From headers are valid. Replace if not.'''
    omsg = email.message_from_bytes(msg)
    orig_id = omsg['message-id']
    orig_date = omsg['date']
    orig_from = omsg['from']
    gyb_changes = []
    _, orig_id_email = email.utils.parseaddr(orig_id)
    if not orig_id_email:
        new_id = email.utils.make_msgid(domain='gyb-restore.local')
        try:
            omsg.replace_header('Message-ID', new_id)
            omsg.add_header('X-GYB-Orig-Msg-Id', orig_id)
            gyb_changes.append('replaced msgid')
        except KeyError:
            omsg.add_header('Message-ID', new_id)
            gyb_changes.append('added msgid')
    if not orig_date:
        new_date = options.cleanup_date
    else:
        parsed_datetime = email.utils.parsedate_to_datetime(orig_date)
        new_date = email.utils.format_datetime(parsed_datetime)
        # preserve timezone values in parenthesis at end of date header
        # Python doesn't generate these but they seem to be valid and common.
        tz_suffix = re.search(r"(\s\(\w{1,6}\))$", orig_date.strip())
        if tz_suffix:
            new_date += tz_suffix.group(1)
        try:
            new_date_gmt = email.utils.format_datetime(parsed_datetime, usegmt=True)
        except ValueError:
            new_date_gmt = 'not valid gmt'
    if not orig_date or (orig_date != new_date and orig_date != new_date_gmt):
        try:
            omsg.replace_header('Date', new_date)
            omsg.add_header('X-GYB-Orig-Msg-Date', orig_date)
            gyb_changes.append('replaced date')
        except KeyError:
            omsg.add_header('Date', new_date)
            gyb_changes.append('added date')
    new_from = cleanup_from(orig_from)
    if orig_from != new_from:
        try:
            omsg.replace_header('From', new_from)
            omsg.add_header('X-GYB-Orig-Msg-From', orig_from)
            gyb_changes.append('replaced from')
        except KeyError:
            omsg.add_header('From', new_from)
            gyb_changes.append('added from')
    if gyb_changes:
        omsg.add_header('X-GYB-Changes', ', '.join(gyb_changes))
        omsg.add_header('X-GYB-Changes-Made', email.utils.formatdate(localtime=True))
    return omsg.as_bytes()


def adapt_date_iso(val):
    """Adapt datetime.date to ISO 8601 date."""
    return val.isoformat()

def adapt_datetime_iso(val):
    """Adapt datetime.datetime to timezone-naive ISO 8601 date."""
    return val.isoformat()

def adapt_datetime_epoch(val):
    """Adapt datetime.datetime to Unix timestamp."""
    # yuck, we aren't actually storing timestamps in the GYB database.
    #return int(val.timestamp())
    return str(val)

def convert_date(val):
    """Convert ISO 8601 date to datetime.date object."""
    return datetime.date.fromisoformat(val.decode())

def convert_datetime(val):
    """Convert ISO 8601 datetime to datetime.datetime object."""
    return datetime.datetime.fromisoformat(val.decode())

def convert_timestamp(val):
    """Convert Unix epoch timestamp to datetime.datetime object."""
    # yuck, we aren't actually storing timestamps in the GYB
    # database. I blame the original developer :-)
    # return datetime.datetime.fromtimestamp(int(val))
    my_date = val.decode('UTF-8')
    date_format = '%Y-%m-%d %H:%M:%S'
    try:
        return datetime.datetime.strptime(my_date, date_format)
    except ValueError as v:
        ulr = len(v.args[0].partition('unconverted data remains: ')[2])
        if ulr:
            my_date = datetime.datetime.strptime(my_date[:-ulr], date_format)
        else:
            raise v

def main(argv):
  parsed = SetupOptionParser(argv)
  stats = (PerformanceStats(parsed)
           if parsed.stats and not parsed.version
           and not parsed.shortversion else None)
  token = run_stats.set(stats)
  status = 'failed'
  try:
    result = _run(parsed)
    status = 'completed'
    return result
  except KeyboardInterrupt:
    status = 'interrupted'
    raise
  except SystemExit as exc:
    if exc.code is None or exc.code == 0:
      status = 'completed'
    raise
  finally:
    run_stats.reset(token)
    if stats is not None:
      stats.report(status)


def _run(parsed):
  global options, gmail
  options = parsed
  gmail_limiter.budget = options.quota_per_minute
  if options.debug:
    httplib2.debuglevel = 4

  if options.shortversion:
    sys.stdout.write(__version__)
    sys.exit(0)
  if options.action == 'health-report':
    return health_report(options.local_folder)
  if options.action == 'snapshot-db':
    try:
      return gyb_health.snapshot_db(options.local_folder, options.snapshot_keep, __db_schema_version__)
    except (OSError, sqlite3.Error, ValueError) as exc:
      sys.exit(f'snapshot-db failed: {exc}')
  if options.action in OFFLINE_ACTIONS:
    try:
      if options.action == 'repair-review':
        return repair_review(options.local_folder, options.repair_message)
      if options.action == 'repair-local':
        return repair_local(options.local_folder, options.repair_message,
                            options.repair_all, options.dry_run)
      if options.action == 'integrity-report':
        return integrity_report(options.local_folder)
      return verify_local(options.local_folder)
    except sqlite3.Error as exc:
      if (options.action == 'repair-review' or options.dry_run) and \
          getattr(exc, 'sqlite_errorname', '') == 'SQLITE_READONLY_ROLLBACK':
        sys.exit('SQLite needs to recover a rollback journal. ' + JOURNAL_GUIDANCE)
      sys.exit(f'Cannot verify backup database: {exc}')
  doGYBCheckForUpdates(debug=options.debug)
  if options.version:
    print(getGYBVersion())
    print('Path: %s' % getProgPath())
    print('ConfigPath: %s' % options.config_folder)
    print(ssl.OPENSSL_VERSION)
    anonhttpc = _createHttpObj()
    headers = {'User-Agent': getGYBVersion(' | ')}
    if os.environ.get('GOOGLE_API_CLIENT_CERTIFICATE') and \
     os.environ.get('GOOGLE_API_CLIENT_PRIVATE_KEY'):
      host = 'gmail.mtls.googleapis.com'
    else:
      host = 'gmail.googleapis.com'
    anonhttpc.request(f'https://{host}', headers=headers)
    cipher_name, tls_ver, _ = anonhttpc.connections[f'https:{host}'].sock.cipher()
    print(f'{host} connects using {tls_ver} {cipher_name}')
    sys.exit(0)
  if options.action == 'split-mbox':
    print('split-mbox is no longer necessary and is deprecated. Mbox file size should not impact restore performance in this version.')
    sys.exit(1)
  if not options.email:
    print('ERROR: --email is required.')
    sys.exit(1)
  if options.action in ['restore', 'restore-group', 'restore-mbox'] and \
     options.gmail_search != '-is:chat':
    print('ERROR: --search does not work with restores.')
    sys.exit(1)
  if options.local_folder == 'XXXuse-email-addressXXX':
    options.local_folder = "GYB-GMail-Backup-%s" % options.email
  if options.action == 'create-project':
    doCreateProject()
    sys.exit(0)
  elif options.action == 'delete-projects':
    doDelProjects()
    sys.exit(0)
  elif options.action == 'check-service-account':
    doCheckServiceAccount()
    sys.exit(0)
  if options.extra_reserved_labels:
    global reserved_labels
    reserved_labels = reserved_labels + options.extra_reserved_labels
  if options.extra_system_labels:
    global system_labels
    system_labels = system_labels + options.extra_system_labels
  if not options.service_account:  # 3-Legged OAuth
    getValidOauth2TxtCredentials()
    if not doesTokenMatchEmail():
      sys.exit(9)
    gmail = buildGAPIObject('gmail')
  else:
    gmail = buildGAPIServiceObject('gmail')
  if not os.path.isdir(options.local_folder):
    if options.action in ['backup', 'backup-chat']:
      os.mkdir(options.local_folder)
    elif options.action in ['restore', 'restore-group', 'restore-mbox']:
      print('ERROR: Folder %s does not exist. Cannot restore.'
        % options.local_folder)
      sys.exit(3)

  sqldbfile = os.path.join(options.local_folder, 'msg-db.sqlite')
  # Do we need to initialize a new database?
  newDB = not os.path.isfile(sqldbfile)
  
  # If we're not doing a estimate or if the db file actually exists we open it
  # (creates db if it doesn't exist)
  if options.action not in ['count', 'purge', 'purge-labels', 'print-labels',
    'quota', 'revoke', 'create-label']:
    if options.action not in ['estimate', 'restore-mbox', 'restore-group'] or os.path.isfile(sqldbfile):
      print("\nUsing backup folder %s" % options.local_folder)
      global sqlconn
      global sqlcur
      sqlite3.register_adapter(datetime.date, adapt_date_iso)
      sqlite3.register_adapter(datetime.datetime, adapt_datetime_iso)
      sqlite3.register_adapter(datetime.datetime, adapt_datetime_epoch)
      sqlite3.register_converter("date", convert_date)
      sqlite3.register_converter("datetime", convert_datetime)
      sqlite3.register_converter("timestamp", convert_timestamp)
      sqlconn = sqlite3.connect(sqldbfile,
        detect_types=sqlite3.PARSE_DECLTYPES)
      sqlcur = sqlconn.cursor()
      if newDB:
        initializeDB(sqlconn, options.email)
      db_settings = get_db_settings(sqlcur)
      check_db_settings(db_settings, options.action, options.email)
      if options.action not in ['restore', 'restore-group', 'restore-mbox']:
        if db_settings['db_version'] <  __db_schema_version__:
          convertDB(sqlconn, db_settings['db_version'])
          db_settings = get_db_settings(sqlcur)
        if options.action == 'reindex':
          getMessageIDs(sqlconn, options.local_folder)
          rebuildUIDTable(sqlconn)
          sqlconn.commit()
          sys.exit(0)
    else:
      sqlconn = sqlite3.connect(':memory:')
      sqlcur = sqlconn.cursor()

  if options.action in ['backup', 'backup-chat'] and not newDB:
    try:
      ensure_integrity_table(sqlconn)
    except sqlite3.Error as exc:
      sys.exit(f'Cannot initialise backup integrity table: {exc}')

  # BACKUP #
  if options.action == 'backup':
    if options.batch_size == 0:
      options.batch_size = 10
    page_message = 'Got %%total_items%% Message IDs'
    messages_to_process = callGAPIpages(gmail.users().messages(),
      'list', items='messages', page_message=page_message, maxResults=500,
      userId='me', includeSpamTrash=options.spamtrash, q=options.gmail_search,
      fields='nextPageToken,messages/id')
    # A mailbox changing during pagination can return a UID more than once.
    messages_to_process = list({m['id']: m for m in messages_to_process}.values())
    backup_path = options.local_folder
    if not os.path.isdir(backup_path):
      os.mkdir(backup_path)
    messages_to_backup = []
    messages_to_refresh = []
    # Determine which messages from the search we haven't processed before.
    print("GYB needs to examine %s messages" % len(messages_to_process))
    if options.verify_online:
      messages_to_backup, comparisons, messages_to_refresh = plan_online_backup(messages_to_process)
    else:
      for message_num in messages_to_process:
        if not newDB and message_is_backed_up(message_num['id'], sqlcur, sqlconn,
          options.local_folder):
          messages_to_refresh.append(message_num['id'])
        else:
          messages_to_backup.append(message_num['id'])
    print("GYB already has a backup of %s messages" %
      (len(messages_to_process) - len(messages_to_backup)))
    print("GYB needs to backup %s messages" % len(messages_to_backup))
    download_raw_messages(messages_to_backup, backup_message)
    if options.verify_online:
      print(f'GYB selected {len(comparisons)} existing messages for online comparison')
      download_raw_messages(comparisons.keys(), verify_message, sizes=comparisons)

    if not options.refresh:
      messages_to_refresh = []
    refreshed_messages = 0
    refresh_count = len(messages_to_refresh)
    print("GYB needs to refresh %s messages" % refresh_count)
    gbatch = {}
    for a_message in messages_to_refresh:
      gbatch[a_message] = gmail.users().messages().get(userId='me',
        id=a_message, format='minimal',
        fields='id,labelIds,sizeEstimate')
      if len(gbatch) >= min(options.batch_size, READ_LIMIT):
        refreshed_messages += executeReadBatch(gmail, gbatch, refresh_message, sqlconn)
        gbatch = {}
        rewrite_line("refreshed %s of %s messages" %
          (refreshed_messages, refresh_count))
    if gbatch:
      refreshed_messages += executeReadBatch(gmail, gbatch, refresh_message, sqlconn)
      rewrite_line("refreshed %s of %s messages" %
        (refreshed_messages, refresh_count))
    print("\n")

  # BACKUP-CHAT
  elif options.action == 'backup-chat':
    if options.batch_size == 0:
      options.batch_size = 10
    if options.gmail_search == '-is:chat':
      options.gmail_search = 'is:chat'
    page_message = 'Got %%total_items%% Chat IDs'
    messages_to_process = callGAPIpages(gmail.users().messages(),
      'list', items='messages', page_message=page_message, maxResults=500,
      userId='me', includeSpamTrash=options.spamtrash, q=options.gmail_search,
      fields='nextPageToken,messages/id')
    # A mailbox changing during pagination can return a UID more than once.
    messages_to_process = list({m['id']: m for m in messages_to_process}.values())
    backup_path = options.local_folder
    if not os.path.isdir(backup_path):
      os.mkdir(backup_path)
    messages_to_backup = []
    # Determine which messages from the search we haven't processed before.
    print("GYB needs to examine %s Chats" % len(messages_to_process))
    for message_num in messages_to_process:
      if newDB or not message_is_backed_up(message_num['id'], sqlcur, sqlconn,
              options.local_folder):
        messages_to_backup.append(message_num['id'])
    print("GYB already has a backup of %s Chats" %
      (len(messages_to_process) - len(messages_to_backup)))
    backup_count = len(messages_to_backup)
    print("GYB needs to backup %s Chats" % backup_count)
    if options.memory_limit:
      memory_limit = options.memory_limit * 1024 * 1024
      message_sizes = getSizeOfMessages(messages_to_backup, gmail)
      request_size = 0
    backed_up_messages = 0
    gbatch = {}
    for a_message in messages_to_backup:
      if options.memory_limit:
        request_size += message_sizes[a_message]
      if len(gbatch) >= min(options.batch_size, READ_LIMIT) or (options.memory_limit and request_size >= memory_limit):
        backed_up_messages += executeReadBatch(gmail, gbatch, backup_chat, sqlconn)
        gbatch = {}
        if options.memory_limit:
          request_size = message_sizes[a_message]
        rewrite_line("backed up %s of %s Chats" %
          (backed_up_messages, backup_count))
      gbatch[a_message] = gmail.users().messages().get(userId='me',
        id=a_message, format='full',
        fields='id,threadId,internalDate,labelIds,payload')
    if gbatch:
      backed_up_messages += executeReadBatch(gmail, gbatch, backup_chat, sqlconn)
      rewrite_line("backed up %s of %s messages" %
        (backed_up_messages, backup_count))
    print("\n")

  # RESTORE #
  elif options.action == 'restore':
    if options.batch_size == 0:
      options.batch_size = 1
    options.batch_size = min(options.batch_size, IMPORT_LIMIT)
    resumedb = os.path.join(options.local_folder, 
                            "%s-restored.sqlite" % options.email)
    if options.noresume:
      try:
        os.remove(resumedb)
      except OSError:
        pass
      except IOError:
        pass
    sqlcur.execute('ATTACH ? as resume', (resumedb,))
    sqlcur.executescript('''CREATE TABLE IF NOT EXISTS resume.restored_messages 
                        (message_num INTEGER PRIMARY KEY); 
                        CREATE TEMP TABLE skip_messages (message_num INTEGER \
                          PRIMARY KEY);''')
    sqlcur.execute('''INSERT INTO skip_messages SELECT message_num from \
      restored_messages''')
    sqlcur.execute('''SELECT message_num, message_internaldate, \
      message_filename FROM messages
                      WHERE message_num NOT IN skip_messages ORDER BY \
                      message_internaldate DESC''') # All messages

    messages_to_restore_results = sqlcur.fetchall()
    restore_count = len(messages_to_restore_results)
    current = 0
    gbatch = {}
    max_batch_bytes = 8 * 1024 * 1024
    current_batch_bytes = 5000 # accounts for metadata
    largest_in_batch = 0
    for x in messages_to_restore_results:
      current += 1
      message_filename = x[2]
      message_num = x[0]
      if not os.path.isfile(os.path.join(options.local_folder,
        message_filename)):
        print('WARNING! file %s does not exist for message %s'
          % (os.path.join(options.local_folder, message_filename),
            message_num))
        print('  this message will be skipped.')
        continue
      with open(os.path.join(options.local_folder, message_filename), 'rb') as f:
          full_message = f.read()
      if options.cleanup:
          full_message = message_hygiene(full_message)
      labels = []
      if not options.strip_labels:
        sqlcur.execute('SELECT DISTINCT label FROM labels WHERE message_num \
          = ?', (message_num,))
        labels_results = sqlcur.fetchall()
        for l in labels_results:
          if options.label_prefix:
            if l[0].lower() != 'unread':
              labels.append(options.label_prefix[0] + "/" + l[0])
            else:
              labels.append(l[0])
          else:
            if l == ('CHAT',):
              l = ('Chats_restored',)
            labels.append(l[0])
      if options.label_restored:
        for restore_label in options.label_restored:
          labels.append(restore_label)
      labelIds = labelsToLabelIds(labels)
      body = {'labelIds': labelIds}
      b64_message_size = (len(full_message)/3) * 4
      if b64_message_size > 1 * 1024 * 1024 or options.batch_size == 1:
        # don't batch/raw >1mb messages, just do single
        rewrite_line('restoring %s message (%s/%s)' %
          (humansize(b64_message_size), current, restore_count))
        fstr = BytesIO(full_message)
        media = MediaIoBaseUpload(fstr, mimetype='message/rfc822', resumable=True)
        response = callGAPI(gmail.users().messages(), 'import_',
          userId='me', media_body=media, body=body, deleted=options.vault, neverMarkSpam=True)
        restored_message(str(message_num), response, None)
        rewrite_line('restored single large message (%s/%s)' % (current,
          restore_count))
        continue
      if b64_message_size > largest_in_batch:
        largest_in_batch = b64_message_size
      raw_message = base64.urlsafe_b64encode(full_message).decode('utf-8')
      body['raw'] = raw_message
      current_batch_bytes += len(raw_message)
      for labelId in labelIds:
        current_batch_bytes += len(labelId)
      if len(gbatch) > 0 and current_batch_bytes > max_batch_bytes:
        # this message would put us over max, execute current batch first
        rewrite_line("restoring %s messages (%s/%s)" % (len(gbatch),
          current, restore_count))
        executeImportBatch(gmail, gbatch)
        gbatch = {}
        sqlconn.commit()
        current_batch_bytes = 5000
        largest_in_batch = 0
      gbatch[str(message_num)] = gmail.users().messages().import_(userId='me',
        body=body, fields='id', deleted=options.vault,
        neverMarkSpam=True)
      if len(gbatch) == options.batch_size:
        rewrite_line("restoring %s messages (%s/%s)" % (len(gbatch),
          current, restore_count))
        executeImportBatch(gmail, gbatch)
        gbatch = {}
        sqlconn.commit()
        current_batch_bytes = 5000
        largest_in_batch = 0
    if len(gbatch) > 0:
      rewrite_line("restoring %s messages (%s/%s)" % (len(gbatch),
        current, restore_count))
      executeImportBatch(gmail, gbatch)
      sqlconn.commit()
    print("\n")
    sqlconn.commit()
    sqlconn.execute('DETACH resume')
    sqlconn.commit()

 # RESTORE-MBOX #
  elif options.action == 'restore-mbox':
    if options.batch_size == 0:
      options.batch_size = 1
    options.batch_size = min(options.batch_size, IMPORT_LIMIT)
    resumedb = os.path.join(options.local_folder,
                            "%s-restored.sqlite" % options.email)
    if options.noresume:
      try:
        os.remove(resumedb)
      except OSError:
        pass
      except IOError:
        pass
    sqlcur.execute('ATTACH ? as mbox_resume', (resumedb,))
    sqlcur.executescript('''CREATE TABLE
                        IF NOT EXISTS mbox_resume.restored_messages
                        (message_num TEXT PRIMARY KEY)''')
    sqlcur.execute('SELECT message_num FROM mbox_resume.restored_messages')
    messages_to_skip_results = sqlcur.fetchall()
    messages_to_skip = []
    for a_message in messages_to_skip_results:
      messages_to_skip.append(a_message[0])
    current_batch_bytes = 5000
    gbatch = {}
    max_batch_bytes = 8 * 1024 * 1024
    # Look for Google Vault XML and CSV metadata which contains message labels map
    vault_label_map = {}
    vault_csv_label_map = {}
    if not options.strip_labels:
      for path, subdirs, files in os.walk(options.local_folder):
        for filename in files:
          file_suffix = filename[-4:].lower()
          if file_suffix not in ['.xml', '.csv']:
            continue
          file_path = os.path.join(path, filename)
          print("\nReading Vault labels from %s file %s" % (humansize(file_path), file_path))
          print("large files may take some time to read...")
          if file_suffix == '.xml':
              for _, elem in etree.iterparse(file_path, events=('end',)):
                  if elem.tag == 'Document':
                      labels = ''
                      fileid = None
                      for tag in elem.iter('Tag'):
                          if tag.attrib['TagName'] == 'Labels':
                              labels = tag.attrib.get('TagValue', '')
                      for file in elem.iter('ExternalFile'):
                          fileid = file.attrib.get('FileName', None)
                      if fileid and labels:
                          vault_label_map[fileid] = labels
                  elem.clear()  # keep memory usage down on very large files
          elif file_suffix == '.csv':
              with open(file_path, 'r') as f:
                  csv_data = DictReader(f)
                  for row in csv_data:
                      msg_id = row.get('Rfc822MessageId')
                      if msg_id:
                          vault_csv_label_map[msg_id] = row.get('Labels', '')
    # Look for and restore mbox files
    for path, subdirs, files in os.walk(options.local_folder):
      for filename in files:
        file_extension = filename.split('.')[-1]
        if file_extension not in mbox_extensions:
          continue
        file_path = os.path.join(path, filename)
        print("\nRestoring from %s file %s..." % (humansize(file_path), file_path))
        mbox = fmbox.fmbox(file_path)
        current = 0
        while True:
          current += 1
          message_marker = '%s-%s' % (file_path, current)
          # shorten request_id to prevent content-id errors
          request_id = hashlib.md5(message_marker.encode('utf-8')).hexdigest()[:25]
          if request_id in messages_to_skip:
            rewrite_line(' skipping already restored message #%s' % (current,))
            try:
              mbox.skip()
            except StopIteration:
              break
            continue
          try:
            message = mbox.next()
          except StopIteration:
            break
          mbox_pct = percentage(mbox._mbox_position, mbox._mbox_size)
          deleted = options.vault
          labels = options.label_restored.copy()
          if not options.strip_labels:
            if vault_label_map:
              mbox_from = message.get_from()
              mbox_fileid = mbox_from.split('@')[0]
              labels_str = vault_label_map.get(mbox_fileid, '')
            elif vault_csv_label_map:
                # message id (minus < and >)
                msg_id = message.get_header(b'message-id', case_insensitive=True)[1:-2]
                labels_str = vault_csv_label_map.get(msg_id, '')
            else:
              labels_str = message.get_header(b'X-Gmail-Labels')
            mybytes, encoding = email.header.decode_header(labels_str)[0]
            if encoding != None:
              try:
                labels_str = mybytes.decode(encoding)
              except UnicodeDecodeError:
                pass
            labels.extend([p.strip(string.whitespace+'\"') for p in re.split("(,|\\\".*?\\\"|'.*?')", labels_str) if p.strip(',')])
          cased_labels = []
          for label in labels:
            if label == '' or label == None:
              labels.remove(label)
              continue
            label = label.strip()
            if label == '^OPENED':
              labels.remove(label)
              continue
            elif label == '^DELETED':
              deleted = True
              labels.remove(label)
              continue
            elif label[0] == '^':
              label = label[1:]
            if label.lower() in reserved_labels:
              label = label.upper()
              if label in ['CHAT', 'CHATS']:
                cased_labels.append('Chats_restored')
                continue
              if label == 'DRAFTS':
                label = 'DRAFT' 
              cased_labels.append(label)
            else:
              cased_labels.append(label)
          labelIds = labelsToLabelIds(cased_labels)
          rewrite_line(" message %s - %s%%" % (current, mbox_pct))
          full_message = message.as_bytes()
          if options.cleanup:
              full_message = message_hygiene(full_message)
          body = {}
          if labelIds:
            body['labelIds'] = labelIds
          b64_message_size = (len(full_message)/3) * 4
          rewrite_line(" reading message %s... - %s%%" % (current, mbox_pct))
          if b64_message_size > 1 * 1024 * 1024:
            # don't batch/raw >1mb messages, just do single
            rewrite_line(" restoring %s message %s - %s%%" % (humansize(b64_message_size),current,mbox_pct))
            fstr = BytesIO(full_message)
            media = MediaIoBaseUpload(fstr, mimetype='message/rfc822', resumable=True)
            response = callGAPI(gmail.users().messages(), 'import_',
              userId='me', media_body=media, body=body, deleted=deleted, neverMarkSpam=True)
            restored_message(request_id, response, None)
            rewrite_line(" restored single large message (%s)" % (current,))
            continue
          raw_message = base64.urlsafe_b64encode(full_message).decode('utf-8')
          body['raw'] = raw_message
          current_batch_bytes += len(raw_message)
          if len(gbatch) > 0 and current_batch_bytes > max_batch_bytes:
            # this message would put us over max, execute current batch first
            rewrite_line(" restoring %s messages %s - %s%%" % (len(gbatch), current, mbox_pct))
            executeImportBatch(gmail, gbatch)
            gbatch = {}
            sqlconn.commit()
            current_batch_bytes = 5000
            largest_in_batch = 0
          gbatch[request_id] = gmail.users().messages().import_(userId='me',
            body=body, fields='id',
            deleted=deleted, neverMarkSpam=True)
          if len(gbatch) == options.batch_size:
            rewrite_line(" restoring %s messages (%s) - %s%%" % (len(gbatch), current, mbox_pct))
            executeImportBatch(gmail, gbatch)
            gbatch = {}
            sqlconn.commit()
            current_batch_bytes = 5000
            largest_in_batch = 0
        if len(gbatch) > 0:
          rewrite_line( "restoring %s messages (%s)" % (len(gbatch), current,))
          executeImportBatch(gmail, gbatch)
          gbatch = {}
          current_batch_bytes = 5000
          sqlconn.commit()
    print('\ndone!')
    sqlconn.commit()
    sqlconn.execute('DETACH mbox_resume')
    sqlconn.commit()

  # RESTORE-GROUP #
  elif options.action == 'restore-group':
    if not options.service_account:  # 3-Legged OAuth
      gmig = buildGAPIObject('groupsmigration')
    else:
      gmig = buildGAPIServiceObject('groupsmigration')
    max_message_size = gmig._rootDesc['resources']['archive']['methods']['insert']['mediaUpload']['maxSize']
    print('Groups supports restore of messages up to %s' % max_message_size)
    resumedb = os.path.join(options.local_folder,
                            "%s-restored.sqlite" % options.email)
    if options.noresume:
      try:
        os.remove(resumedb)
      except OSError:
        pass
      except IOError:
        pass
    # if msg-db.sqlite exists assume this is a GYB format folder
    # otherwise look for mbox files
    gyb_format = os.path.isfile(os.path.join(options.local_folder, 'msg-db.sqlite'))
    if gyb_format:
      sqlcur.execute('ATTACH ? as resume', (resumedb,))
      sqlcur.executescript('''CREATE TABLE IF NOT EXISTS resume.restored_messages
                        (message_num INTEGER PRIMARY KEY);
          CREATE TEMP TABLE skip_messages (message_num INTEGER PRIMARY KEY);''')
      sqlcur.execute('''INSERT INTO skip_messages SELECT message_num
        FROM restored_messages''')
      sqlcur.execute('''SELECT message_num, message_internaldate,
        message_filename FROM messages
            WHERE message_num NOT IN skip_messages
              ORDER BY message_internaldate DESC''')
      messages_to_restore_results = sqlcur.fetchall()
      restore_count = len(messages_to_restore_results)
      current = 0
      for x in messages_to_restore_results:
        current += 1
        rewrite_line("restoring message %s of %s from %s" %
          (current, restore_count, x[1]))
        message_num = x[0]
        message_filename = x[2]
        if not os.path.isfile(os.path.join(options.local_folder,
          message_filename)):
          print('WARNING! file %s does not exist for message %s' %
            (os.path.join(options.local_folder, message_filename), message_num))
          print('  this message will be skipped.')
          continue
        with open(os.path.join(options.local_folder, message_filename), 'rb') as f:
            full_message = f.read()
        if options.cleanup:
            full_message = message_hygiene(full_message)
        restore_msg_to_group(gmig, full_message, message_num, sqlconn)
    else: # mbox format
        sqlcur.execute('ATTACH ? as resume', (resumedb,))
        sqlcur.executescript('''CREATE TABLE
                            IF NOT EXISTS resume.restored_messages
                            (message_num TEXT PRIMARY KEY)''')
        sqlcur.execute('SELECT message_num FROM resume.restored_messages')
        messages_to_skip_results = sqlcur.fetchall()
        messages_to_skip = []
        for a_message in messages_to_skip_results:
          messages_to_skip.append(a_message[0])
            # Look for and restore mbox files
        for path, subdirs, files in os.walk(options.local_folder):
          for filename in files:
            file_extension = filename.split('.')[-1]
            if file_extension not in mbox_extensions:
              continue
            file_path = os.path.join(path, filename)
            print("\nRestoring from %s file %s..." % (humansize(file_path), file_path))
            mbox = fmbox.fmbox(file_path)
            current = 0
            while True:
              current += 1
              message_marker = '%s-%s' % (file_path, current)
              # shorten request_id to prevent content-id errors
              request_id = hashlib.md5(message_marker.encode('utf-8')).hexdigest()[:25]
              if request_id in messages_to_skip:
                rewrite_line(' skipping already restored message #%s' % (current,))
                try:
                  mbox.skip()
                except StopIteration:
                  break
                continue
              try:
                message = mbox.next()
              except StopIteration:
                break
              mbox_pct = percentage(mbox._mbox_position, mbox._mbox_size)
              rewrite_line(" message %s - %s%%" % (current, mbox_pct))
              full_message = message.as_bytes()
              if options.cleanup:
                  full_message = message_hygiene(full_message)
              restore_msg_to_group(gmig, full_message, request_id, sqlconn)
    sqlconn.commit()
    sqlconn.execute('DETACH resume')
    sqlconn.commit()

  # COUNT 
  elif options.action == 'count':
    if options.batch_size == 0:
      options.batch_size = 10
    messages_to_process = callGAPIpages(gmail.users().messages(),
      'list', items='messages', maxResults=500,
      userId='me', includeSpamTrash=options.spamtrash, q=options.gmail_search,
      fields='nextPageToken,messages/id')
    estimate_count = len(messages_to_process)
    print("%s,%s" % (options.email, estimate_count))

  # PURGE #
  elif options.action == 'purge':
    if options.batch_size == 0:
      options.batch_size = 1000
    page_message = 'Got %%total_items%% Message IDs'
    messages_to_process = callGAPIpages(gmail.users().messages(),
      'list', items='messages', page_message=page_message,
      userId='me', includeSpamTrash=True, q=options.gmail_search,
      maxResults=500, fields='nextPageToken,messages/id')
    purge_count = len(messages_to_process)
    purged_messages = 0
    i = 0
    purge_chunks = [[]]
    for a_message in messages_to_process:
      purge_chunks[i].append(a_message['id'])
      if len(purge_chunks[i]) == options.batch_size:
        i += 1
        purge_chunks.append([])
      purged_messages += 1
    n = 0
    for purge_chunk in purge_chunks:
      if purge_chunk: # make sure we actually have some IDs
        n = n + len(purge_chunk)
        callGAPI(gmail.users().messages(), function='batchDelete',
          userId='me', body={'ids': purge_chunk})
        rewrite_line("purged %s of %s messages" % (n, purge_count))
    print("\n")

  # PURGE-LABELS #
  elif options.action == 'purge-labels':
    pattern = options.gmail_search
    safe_chars = "-_.() %s%s" % (string.ascii_letters, string.digits)
    if pattern == '-is:chat':
      pattern = '.*'
    pattern = re.compile(pattern)
    existing_labels = callGAPI(gmail.users().labels(), 'list',
      userId='me', fields='labels(id,name,type)')
    for label_result in existing_labels['labels']:
      if label_result['type'] == 'system' or not \
        pattern.search(label_result['name']):
        continue
      try:
        rewrite_line('Deleting label %s' % label_result['name'])
      except UnicodeEncodeError:
        printable_name = ''.join(c for c in label_result['name'] if c in safe_chars)
        rewrite_line('Deleting label %s' % printable_name)
      callGAPI(gmail.users().labels(), 'delete',
        userId='me', id=label_result['id'])
    print('\n')

  # PRINT-LABELS #
  elif options.action == 'print-labels':
    safe_chars = "-_.() %s%s" % (string.ascii_letters, string.digits)
    labels = callGAPI(gmail.users().labels(), 'list',
                               userId='me', fields='labels(id,name,type)')
    all_system_labels = [label for label in labels.get('labels') if label['type'] == 'system']
    all_user_labels = [label for label in labels.get('labels') if label['type'] != 'system']
    all_system_labels = sorted(all_system_labels, key = lambda i: i['name'])
    all_user_labels = sorted(all_user_labels, key = lambda i: i['name'])
    for label_list in [all_system_labels, all_user_labels]:
      for label in label_list:
        try:
          print('%s (%s)' % (label['name'], label['id']))
        except UnicodeEncodeError:
          printable_name = ''.join(c for c in label['name'] if c in safe_chars)
          print('%s: (%s)' % (printable_name, label['id']))
    print('\n')

  # QUOTA #
  elif options.action == 'quota':
    if not options.service_account:  # 3-Legged OAuth
      drive = buildGAPIObject('drive')
    else:
      drive = buildGAPIServiceObject('drive')
    quota_results = callGAPI(drive.about(), 'get',
      fields='quotaBytesTotal,quotaBytesUsedInTrash,quotaBytesUsedAggregate,qu\
otaBytesByService,quotaType')
    for key in quota_results:
      if key == 'quotaBytesByService':
        print('Service Usage:')
        for service in quota_results[key]:
          myval = int(service['bytesUsed'])
          myval = bytes_to_larger(myval)
          service_name = '%s%s' % (service['serviceName'][0],
            service['serviceName'][1:].lower())
          print(' %s: %s' % (service_name, myval))
        continue
      myval = quota_results[key]
      mysize = ''
      if myval.isdigit():
        myval = bytes_to_larger(myval)
      print('%s: %s' % (key, myval))

  # REVOKE
  elif options.action == 'revoke':
    if options.service_account:
      print('ERROR: --action revoke does not work with --service-account')
      sys.exit(5)
    auth_as = options.use_admin if options.use_admin else options.email
    oauth2file = os.path.join(options.config_folder, '%s.cfg' % auth_as)
    credentials = getOauth2TxtStorageCredentials()
    if credentials is None:
      return
    simplehttp = _createHttpObj()
    params = {'token': credentials.refresh_token}
    revoke_uri = 'https://accounts.google.com/o/oauth2/revoke?%s' % urlencode(params)
    sys.stdout.write('This authorizaton token will self-destruct in 3...')
    sys.stdout.flush()
    time.sleep(1)
    sys.stdout.write('2...')
    sys.stdout.flush()
    time.sleep(1)
    sys.stdout.write('1...')
    sys.stdout.flush()
    time.sleep(1)
    sys.stdout.write('boom!\n')
    sys.stdout.flush()
    simplehttp.request(revoke_uri, 'GET')
    os.remove(oauth2file)

  # ESTIMATE #
  elif options.action == 'estimate':
    if options.batch_size == 0:
      options.batch_size = 10
    page_message = 'Got %%total_items%% Message IDs'
    messages_to_process = callGAPIpages(gmail.users().messages(),
      'list', items='messages', page_message=page_message,
      userId='me', includeSpamTrash=options.spamtrash, q=options.gmail_search,
      maxResults=500, fields='nextPageToken,messages/id')
    messages_to_process = list({m['id']: m for m in messages_to_process}.values())
    estimate_path = options.local_folder
    if not os.path.isdir(estimate_path):
      os.mkdir(estimate_path)
    messages_to_estimate = []
    #Determine which messages from the search we haven't processed before.
    print("GYB needs to examine %s messages" % len(messages_to_process))
    for message_num in messages_to_process:
      if not newDB and os.path.isfile(sqldbfile) and message_is_backed_up(message_num['id'], sqlcur,
        sqlconn, options.local_folder):
        pass
      else:
        messages_to_estimate.append(message_num['id'])
    print("GYB already has a backup of %s messages" %
      (len(messages_to_process) - len(messages_to_estimate)))
    getSizeOfMessages(messages_to_estimate, gmail)

  # CREATE-LABEL
  elif options.action == 'create-label':
    labels = options.label_restored
    for label in labels:
      createLabel(label)

if __name__ == '__main__':
  if sys.version_info[0] < 3 or sys.version_info[1] < 7:
    print('ERROR: GYB requires Python 3.7 or greater.')
    sys.exit(3)
  elif sys.version_info[1] >= 7:
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.stdin.reconfigure(encoding='utf-8', errors='backslashreplace')
  if sys.platform.startswith('win'):
    multiprocessing.freeze_support()
  try:
    main(sys.argv[1:])
  except MemoryError:
    print('''ERROR: GYB ran out of memory during %s. Try the following:

1) Use a 64-bit version of GYB. It has access to more memory.
2) Add "--memory-limit 100" argument to GYB to reduce memory usage.''' % options.action)
    sys.exit(5)
  except ssl.SSLError as e:
    if e.reason == 'NO_PROTOCOLS_AVAILABLE':
      print('ERROR: %s - Please adjust your --tls-min-version and --tls-max-version arguments.' % e.reason)
    else:
      raise
  except KeyboardInterrupt:
    try:
      sqlconn.commit()
      sqlconn.close()
      print()
    except NameError:
      pass
    sys.exit(4)
