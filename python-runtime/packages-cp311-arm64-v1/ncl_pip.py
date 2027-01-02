"""Serialized, offline pip jobs for the embedded Android experiment.

This uses pip's command entry point in the dedicated Python worker. In-process
pip is not an upstream-supported API: do not run another Python task concurrently
and do not treat this experimental wrapper as a general-purpose package manager.
Only a complete, pinned GitHub wheel bundle is accepted, with hashes required.
"""
import contextlib
import builtins
import hashlib
import importlib
import io
import json
import logging
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import time
import uuid
import zipfile

MEDIA = Path('/data/data/com.sandboxol.blockymods.channel.official/Media')
TARGET = MEDIA / 'site-packages'


class Capture(io.TextIOBase):
    def __init__(self):
        self.parts = []
        self.remaining = 128 * 1024

    def write(self, text):
        text = str(text)
        self.parts.append(text[:self.remaining])
        self.remaining = max(0, self.remaining - len(text))
        return len(text)

    def flush(self):
        pass

    def value(self):
        return ''.join(self.parts)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def install(request):
    started = time.time()
    manifest = request['manifest']
    if manifest['python'] != '3.11' or manifest['abi'] != 'arm64-v8a':
        raise ValueError('This wheel bundle is for CPython 3.11 ARM64 Android')
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError('The running interpreter is not CPython 3.11')
    requested = sorted(request.get('packages', manifest['packages']))
    if requested != sorted(manifest['packages']):
        raise ValueError('Install the complete pinned bundle: ' + ', '.join(manifest['packages']))
    bundle = Path(request['bundle'])
    if bundle.stat().st_size != manifest['bundle']['size'] or sha256(bundle) != manifest['bundle']['sha256']:
        raise ValueError('Pinned wheel bundle hash mismatch')
    stage = Path(tempfile.mkdtemp(prefix='python-pip-stage-', dir=MEDIA))
    wheelhouse = stage / 'wheelhouse'
    wheelhouse.mkdir()
    paths = {}
    try:
        with zipfile.ZipFile(bundle) as archive:
            expected = {item['name'] for item in manifest['files']}
            if len(archive.namelist()) != len(expected) or set(archive.namelist()) != expected:
                raise ValueError('Unexpected wheel bundle contents')
            for item in manifest['files']:
                path = (wheelhouse / item['name']).resolve()
                if path.parent != wheelhouse.resolve(): raise ValueError('Unsafe wheel path')
                payload = archive.read(item['name'])
                if len(payload) != item['size'] or hashlib.sha256(payload).hexdigest() != item['sha256']:
                    raise ValueError('Wheel hash mismatch: ' + item['name'])
                path.write_bytes(payload)
                paths[item['name']] = path
    except BaseException:
        shutil.rmtree(stage)
        raise
    bootstrap = next(path for name, path in paths.items() if name.startswith('pip-'))
    lockfile = stage / 'requirements-hashed.txt'
    lockfile.write_text(manifest['requirements_lock'], encoding='utf-8')
    install_target = stage / 'site-packages'
    pip_report = stage / 'pip-report.json'
    output = Capture()
    old_argv, old_path, old_env = sys.argv[:], sys.path[:], dict(os.environ)
    old_meta_path, old_path_hooks = sys.meta_path[:], sys.path_hooks[:]
    old_importer_cache = dict(sys.path_importer_cache)
    old_import = builtins.__import__
    old_exception_hook, old_unraisable_hook = sys.excepthook, sys.unraisablehook
    root_logger = logging.getLogger()
    logger_state = [(logger, list(logger.handlers), logger.level, logger.disabled, logger.propagate)
                    for logger in [root_logger] + [entry for entry in logging.Logger.manager.loggerDict.values()
                                                   if isinstance(entry, logging.Logger)]]
    old_disable = logging.root.manager.disable
    old_pip_modules = {name: module for name, module in sys.modules.items()
                       if name == 'pip' or name.startswith('pip.')}
    exit_code = None
    try:
        sys.path.insert(0, str(bootstrap))
        sys.argv = ['pip', '--isolated', '--disable-pip-version-check', 'install',
                    '--no-index', '--no-cache-dir', '--no-input', '--no-compile',
                    '--progress-bar', 'off', '--no-warn-script-location',
                    '--only-binary=:all:', '--platform', 'android_24_arm64_v8a',
                    '--implementation', 'cp', '--python-version', '3.11', '--abi', 'cp311',
                    '--target', str(install_target), '--find-links', str(wheelhouse),
                    '--require-hashes', '--report', str(pip_report), '-r', str(lockfile)]
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                runpy.run_module('pip', run_name='__main__', alter_sys=True)
                exit_code = 0
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        sys.argv[:], sys.path[:] = old_argv, old_path
        sys.meta_path[:], sys.path_hooks[:] = old_meta_path, old_path_hooks
        sys.path_importer_cache.clear()
        sys.path_importer_cache.update(old_importer_cache)
        builtins.__import__ = old_import
        sys.excepthook, sys.unraisablehook = old_exception_hook, old_unraisable_hook
        os.environ.clear()
        os.environ.update(old_env)
        for logger, handlers, level, disabled, propagate in logger_state:
            logger.handlers[:], logger.level = handlers, level
            logger.disabled, logger.propagate = disabled, propagate
        previous_loggers = {id(entry[0]) for entry in logger_state}
        for logger in logging.Logger.manager.loggerDict.values():
            if isinstance(logger, logging.Logger) and id(logger) not in previous_loggers:
                logger.handlers.clear()
                logger.setLevel(logging.NOTSET)
                logger.disabled, logger.propagate = False, True
        logging.disable(old_disable)
        for name in list(sys.modules):
            if name == 'pip' or name.startswith('pip.'): sys.modules.pop(name, None)
        sys.modules.update(old_pip_modules)
    report = {'pid': os.getpid(), 'python': sys.version.split()[0], 'packages': requested,
              'exit_code': exit_code, 'pip_log': output.value(), 'started': started,
              'finished': time.time(), 'bundle_revision': manifest['revision'],
              'verified_wheels': len(paths), 'target': str(TARGET)}
    if exit_code != 0:
        report['ok'] = False
        shutil.rmtree(stage)
        return report
    report['pip_report'] = json.loads(pip_report.read_text(encoding='utf-8'))
    backup = MEDIA / ('site-packages-before-pip-' + uuid.uuid4().hex)
    if TARGET.exists(): TARGET.rename(backup)
    try:
        install_target.rename(TARGET)
    except BaseException:
        if backup.exists(): backup.rename(TARGET)
        raise
    importlib.invalidate_caches()
    if str(TARGET) not in sys.path: sys.path.insert(0, str(TARGET))
    report['ok'] = True
    report['backup'] = str(backup) if backup.exists() else None
    shutil.rmtree(stage)
    return report
