"""install.sh within a sandbox, which only contains a simulated Venus OS file system"""
import os
import shutil
import subprocess

import pytest

from conftest import ROOT

SCRIPT = '/data/inetbox2mqtt/install.sh'
SANDBOX = ['bwrap', '--unshare-all', '--die-with-parent', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
           '--symlink', 'usr/lib', '/lib', '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
if os.path.isdir('/usr/lib64'):
    SANDBOX += ['--symlink', 'usr/lib64', '/lib64']
PAGE = """<!doctype html>
<html>
  <body>
    <script>document.querySelectorAll('[data-qinputcontext]')</script>
  </body>
</html>
"""

if not os.path.exists(os.path.join(ROOT, 'install.sh')):
    pytest.skip('this version does not contain install.sh', allow_module_level=True)
if not shutil.which('bwrap') or subprocess.run([*SANDBOX, 'true'], capture_output=True).returncode:
    pytest.skip('bwrap is required', allow_module_level=True)


class Venus:
    """Simulated file system, only /data survives a firmware update"""
    def __init__(self, directory, tools):
        self.root, self.tools = str(directory), tools
        self.write('fake/udevadm', '#!/bin/sh\necho "udevadm $*" >> /data/calls\n', 0o755)
        self.write('data/calls', '')
        if tools == 'busybox':
            for applet in subprocess.run(['busybox', '--list'], capture_output=True, text=True).stdout.split():
                if applet not in ('sh', 'bash', 'udevadm'):
                    os.symlink(shutil.which('busybox'), self.path(f'fake/{applet}'))
        else:  # Debian uses a link to /etc/alternatives, which doesn't exist within the sandbox
            os.symlink(os.path.realpath(shutil.which('awk')), self.path('fake/awk'))
        self.install_firmware()

    def path(self, name):
        return os.path.join(self.root, name.lstrip('/'))

    def write(self, name, text, mode=0o644):
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        with open(self.path(name), 'w') as f:
            f.write(text)
        os.chmod(self.path(name), mode)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def link(self, name):
        return os.readlink(self.path(name)) if os.path.islink(self.path(name)) else None

    def install_firmware(self):
        for name in ('opt', 'service', 'etc', 'var'):
            shutil.rmtree(self.path(name), ignore_errors=True)
        for name in ('opt/victronenergy/service', 'service', 'etc/udev/rules.d', 'var', 'run', 'data/log'):
            os.makedirs(self.path(name), exist_ok=True)
        self.write('opt/victronenergy/swupdate-scripts/remount-rw.sh', '#!/bin/sh\necho remount >> /data/calls\n', 0o755)
        self.write('var/www/venus/gui-v2/index.html', PAGE)

    def add_repository(self, name='data/inetbox2mqtt'):
        shutil.copytree(ROOT, self.path(name), symlinks=True,
                        ignore=lambda d, names: {'.git', '.venv', 'test', 'doc'} & set(names) if d == ROOT else set())

    def run(self, *command):
        binds = [x for d in ('data', 'opt', 'service', 'etc', 'var', 'run', 'fake') for x in ('--bind', self.path(d), '/' + d)]
        r = subprocess.run([*SANDBOX, *binds, '--setenv', 'PATH', '/fake:/usr/bin:/usr/sbin', *command], capture_output=True, text=True)
        self.code = r.returncode
        return r.stdout + r.stderr

    def is_installed(self):
        base = '/data/inetbox2mqtt/'
        links = {**{f'{d}/{s}': f'{base}service/{s}' for d in ('service', 'opt/victronenergy/service') for s in ('inetbox2mqtt', 'truma-gui')},
                 'etc/inetbox2mqtt': base + 'etc/inetbox2mqtt',
                 'etc/udev/rules.d/zz-serial-starter-override.rules': base + 'etc/udev/rules.d/zz-serial-starter-override.rules',
                 'data/conf/serial-starter.d/ignore-unknown.conf': base + 'etc/serial-starter.d/ignore-unknown.conf'}
        return all(self.link(k) == v for k, v in links.items()) and self.read('var/www/venus/gui-v2/index.html').count('keyboard begin') == 1


@pytest.fixture(params=['gnu', pytest.param('busybox', marks=pytest.mark.skipif(not shutil.which('busybox'), reason='busybox is required'))])
def venus(request, tmp_path):
    v = Venus(tmp_path, request.param)
    v.add_repository()
    return v


def test_installation(venus):
    output = venus.run(SCRIPT)
    assert venus.code == 0 and 'WARNING' not in output, output
    assert venus.is_installed()
    assert venus.read('data/calls').splitlines()[0] == 'remount' and venus.read('data/calls').count('udevadm') == 3
    hook = venus.read('data/rcS.local')
    assert hook.startswith('#!/bin/bash\n') and hook.count(SCRIPT + ' >') == 1
    assert os.access(venus.path('data/rcS.local'), os.X_OK)
    # The page must only be extended
    begin, end = '<!-- inetbox2mqtt keyboard begin -->', '<!-- inetbox2mqtt keyboard end -->\n'
    page = venus.read('var/www/venus/gui-v2/index.html')
    assert page[:page.index(begin)].rstrip(' ') + page[page.index(end) + len(end):] == PAGE
    # Services which are started by daemontools must be executable
    for service in ('inetbox2mqtt', 'truma-gui'):
        for script in ('run', 'log/run'):
            assert os.access(venus.path(f'data/inetbox2mqtt/service/{service}/{script}'), os.X_OK)


def test_second_call_changes_nothing(venus):
    venus.run(SCRIPT)
    before = venus.read('data/rcS.local'), venus.read('var/www/venus/gui-v2/index.html')
    assert venus.run(SCRIPT) == ''
    assert (venus.read('data/rcS.local'), venus.read('var/www/venus/gui-v2/index.html')) == before


def test_firmware_update(venus):
    venus.run(SCRIPT)
    venus.install_firmware()
    assert not venus.is_installed()
    venus.run('/data/rcS.local')
    assert venus.is_installed() and venus.read('data/log/inetbox2mqtt-install.log').count('Linked') == 6


def test_existing_boot_script_is_preserved(venus):
    venus.write('data/rcS.local', '#!/bin/sh\necho mine >> /data/calls\n')
    venus.run(SCRIPT)
    hook = venus.read('data/rcS.local')
    assert hook.count('#!') == 1 and hook.startswith('#!/bin/sh\n') and hook.endswith('echo mine >> /data/calls\n')
    venus.run('/data/rcS.local')
    assert 'mine' in venus.read('data/calls')


def test_part_of_nastia_server(venus):
    """nastia-server has its own boot hook"""
    venus.run(SCRIPT, '--no-boot-hook')
    assert venus.is_installed() and not os.path.exists(venus.path('data/rcS.local'))
    venus.write('data/rcS.local', '#!/bin/bash\n/data/nastia-server/install.sh\n', 0o755)
    venus.run(SCRIPT)
    assert SCRIPT not in venus.read('data/rcS.local')


def test_wrong_directory(venus):
    venus.add_repository('data/elsewhere')
    output = venus.run('/data/elsewhere/install.sh')
    assert venus.code == 1 and output.startswith('[ERROR]') and not os.path.exists(venus.path('etc/inetbox2mqtt'))


@pytest.mark.parametrize('page', [None, '<html><body></body></html>', PAGE.replace('data-qinputcontext', 'other'),
                                  PAGE + '</body>\n'], ids=['missing', 'other format', 'without keyboard', 'two bodies'])
def test_unknown_gui_page_is_not_changed(venus, page):
    name = 'var/www/venus/gui-v2/index.html'
    if page is None:
        os.remove(venus.path(name))
    else:
        venus.write(name, page)
    output = venus.run(SCRIPT)
    assert venus.code == 0 and output.count('WARNING') == 1
    assert venus.link('service/inetbox2mqtt') and (page is None or venus.read(name) == page)
    assert os.listdir(os.path.dirname(venus.path(name))) == ([] if page is None else ['index.html'])


def test_former_patch_is_replaced(venus):
    old = '<!-- nastia-server keyboard begin -->\nold\n<!-- nastia-server keyboard end -->\n'
    venus.write('var/www/venus/gui-v2/index.html', PAGE.replace('  </body>', old + '  </body>'))
    venus.run(SCRIPT)
    page = venus.read('var/www/venus/gui-v2/index.html')
    assert venus.is_installed() and 'nastia-server' not in page and '\nold\n' not in page
