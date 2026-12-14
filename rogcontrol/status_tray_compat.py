"""Install ROG Control's native menu layout into the existing Status Tray host.

No click preferences change. The host still owns its popup, blur and actions.
"""
from pathlib import Path
import argparse
import hashlib
import os
import shutil

UUID = 'status-tray@keithvassallo.com'
IMPORT = "import {buildRogControlMenu} from './rogcontrolMenu.js';\n"
HOOK = '    _buildMenuFromLayout(layout, targetMenu = this.menu) {\n'
CALL = '        if (buildRogControlMenu(this, layout, targetMenu))\n            return;\n'
CSS_BEGIN = '\n/* ROGCONTROL_NATIVE_MENU_BEGIN */\n'
CSS_END = '/* ROGCONTROL_NATIVE_MENU_END */\n'


def transform_js(source, remove=False):
    if remove:
        return source.replace(IMPORT, '').replace(HOOK + CALL, HOOK)
    if IMPORT in source and HOOK + CALL in source:
        return source
    if source.count(HOOK) != 1 or IMPORT in source:
        raise ValueError('Status Tray menu renderer changed; no files modified')
    return IMPORT + source.replace(HOOK, HOOK + CALL)


def transform_css(source, styles, remove=False):
    if CSS_BEGIN in source:
        start = source.index(CSS_BEGIN)
        end = source.index(CSS_END, start) + len(CSS_END)
        source = source[:start] + source[end:]
    return source if remove else source + CSS_BEGIN + styles + CSS_END


def install(extension, assets, remove=False):
    js, css = extension / 'extension.js', extension / 'stylesheet.css'
    old_js, old_css = js.read_text(), css.read_text()
    renderer = extension / 'rogcontrolMenu.js'
    asset_changed = not renderer.exists() or renderer.read_bytes() != (assets / 'rogcontrolMenu.js').read_bytes()
    for source in (assets / 'rogcontrol-icons').glob('*.svg'):
        target = extension / 'rogcontrol-icons' / source.name
        asset_changed |= not target.exists() or target.read_bytes() != source.read_bytes()
    new_js = transform_js(old_js, remove)
    new_css = transform_css(old_css, (assets / 'stylesheet.css').read_text(), remove)
    if not remove:
        state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
        digest = hashlib.sha256((old_js + old_css).encode()).hexdigest()[:12]
        backup = state / 'rogcontrol/backups/status-tray' / digest
        backup.mkdir(parents=True, exist_ok=True)
        for path in (js, css):
            if not (backup / path.name).exists():
                shutil.copy2(path, backup / path.name)
        shutil.copy2(assets / 'rogcontrolMenu.js', extension / 'rogcontrolMenu.js')
        shutil.copytree(assets / 'rogcontrol-icons', extension / 'rogcontrol-icons', dirs_exist_ok=True)
    js.write_text(new_js)
    css.write_text(new_css)
    if remove:
        (extension / 'rogcontrolMenu.js').unlink(missing_ok=True)
        shutil.rmtree(extension / 'rogcontrol-icons', ignore_errors=True)
    return old_js != new_js or old_css != new_css or asset_changed


def extension_dir():
    data = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    return data / 'gnome-shell/extensions' / UUID


def ensure(extension=None, assets=None):
    """Re-apply the layout after a Status Tray update replaced its files.

    Returns True when files changed (GNOME loads them at next login).
    Never raises: the tray must start even if the host changed shape.
    """
    extension = extension_dir() if extension is None else extension
    assets = Path(__file__).with_name('gnome-tray') if assets is None else assets
    if not (extension / 'extension.js').exists() or not (assets / 'rogcontrolMenu.js').exists():
        return False
    try:
        return install(extension, assets)
    except (OSError, ValueError) as error:
        print(f'ROG Control native tray layout: {error}')
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remove', action='store_true')
    args = parser.parse_args()
    extension = extension_dir()
    if not (extension / 'extension.js').exists():
        return 0
    try:
        changed = install(extension, Path(__file__).with_name('gnome-tray'), args.remove)
    except (OSError, ValueError) as error:
        print(f'ROG Control native tray layout: {error}')
        return 1
    if changed:
        print('ROG Control tray menu updated. GNOME loads the new layout at next login.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
