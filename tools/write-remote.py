#!/usr/bin/env python3
"""Create a .flatpakrepo descriptor with the publisher's URL and public signing key."""
import argparse
import base64
import configparser
from pathlib import Path
import subprocess
from urllib.parse import urlparse

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--url', required=True)
p.add_argument('--gpg-key', required=True)
p.add_argument('--title', default='Enzim Applications')
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
u = urlparse(a.url)
if u.scheme != 'https' or not u.netloc or u.username or u.password or u.fragment or any(c in a.url for c in '\r\n'):
    p.error('--url must be an HTTPS repository URL without credentials or fragment')
key = subprocess.check_output(['gpg', '--batch', '--export', '--', a.gpg_key])
if not key: p.error('public signing key not found')
config = configparser.ConfigParser(interpolation=None)
config.optionxform = str
config['Flatpak Repo'] = {'Title': a.title, 'Url': a.url.rstrip('/') + '/',
                          'GPGKey': base64.b64encode(key).decode()}
with a.output.open('w') as stream: config.write(stream)
print('Created', a.output)
