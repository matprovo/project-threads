#!/usr/bin/env python3
"""Fake `hermes` CLI for tests: emulates `hermes cron` (argparse-style help) over $HERMES_HOME/cron/jobs.json.
Never touches a real Hermes install. Logs every argv to $HERMES_HOME/argv.log."""
import argparse, json, os, sys, uuid
home = os.environ['HERMES_HOME']
os.makedirs(os.path.join(home, 'cron'), exist_ok=True)
jobs_path = os.path.join(home, 'cron', 'jobs.json')
with open(os.path.join(home, 'argv.log'), 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\n')
def load():
    try:
        return json.load(open(jobs_path))
    except FileNotFoundError:
        return {'jobs': []}
def save(d):
    json.dump(d, open(jobs_path, 'w'))
p = argparse.ArgumentParser(prog='hermes')
sub = p.add_subparsers(dest='cmd')
cron = sub.add_parser('cron').add_subparsers(dest='verb')
c = cron.add_parser('create')
c.add_argument('--name'); c.add_argument('--deliver'); c.add_argument('--workdir')
c.add_argument('schedule'); c.add_argument('prompt')
for v in ('pause', 'resume'):
    cron.add_parser(v).add_argument('job_id')
r = cron.add_parser('remove'); r.add_argument('--yes', action='store_true'); r.add_argument('job_id')
a = p.parse_args()
d = load()
if a.verb == 'create':
    if a.schedule == 'bad':
        print('error: invalid schedule', file=sys.stderr); sys.exit(2)
    d['jobs'].append({'id': uuid.uuid4().hex[:8], 'name': a.name, 'schedule': {'expr': a.schedule}, 'prompt': a.prompt,
                      'deliver': a.deliver, 'workdir': a.workdir, 'paused': False, 'next_run_at': '2026-12-12T09:00:00Z'})
elif a.verb in ('pause', 'resume'):
    for j in d['jobs']:
        if j['id'] == a.job_id: j['paused'] = a.verb == 'pause'
elif a.verb == 'remove':
    if not a.yes:
        print('refusing without --yes', file=sys.stderr); sys.exit(1)
    d['jobs'] = [j for j in d['jobs'] if j['id'] != a.job_id]
save(d)
