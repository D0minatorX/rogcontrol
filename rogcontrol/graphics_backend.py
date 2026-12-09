"""Installed graphics mode backend.

The installer writes one value for the user's installation. Existing installs
without this file continue to use supergfxctl.
"""

from pathlib import Path


BACKEND_FILE = Path.home() / ".config" / "rogcontrol-graphics-backend"


def selected_backend():
    try:
        value = BACKEND_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return "supergfxctl"
    return value if value in ("supergfxctl", "cardwire") else "supergfxctl"


def using_cardwire():
    return selected_backend() == "cardwire"


def _save_backend(value):
    """Publish the choice atomically for GUI, CLI and background readers."""
    import os
    import tempfile
    BACKEND_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.rogcontrol-backend-', dir=BACKEND_FILE.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(value + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, BACKEND_FILE)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def switch_backend(target, *, expected=None):
    """Change backend from the app after the user confirms the handover."""
    return _change_backend(target, expected=expected, reconcile=False)


def configure_backend(target):
    """Installer entry point: reconcile services even for an unchanged choice."""
    return _change_backend(target, reconcile=True)


def _change_backend(target, *, expected=None, reconcile=False):
    from . import hardware as h
    from .profile_requests import hardware_apply_lock
    if target not in ('supergfxctl', 'cardwire'):
        raise ValueError('Unsupported graphics backend')
    with hardware_apply_lock():
        previous = selected_backend()
        if expected is not None and previous != expected:
            raise RuntimeError('Graphics backend changed; refresh and retry.')
        if previous == target and not reconcile:
            return 'Already using ' + target
        if not h.have_cmd(target):
            raise RuntimeError(target + ' is not installed. Run the installer first.')
        if target == 'cardwire':
            if not h.cardwire_session_supported():
                raise RuntimeError(h.CARDWIRE_WAYLAND_MESSAGE)
            if previous != target and (h.gpu_mux_is_dgpu() is True or h.read_supergfx_mode() != 'Hybrid'):
                raise RuntimeError('Select Hybrid in Quick access and finish any logout or reboot before switching to Cardwire.')
        if previous != target and previous == 'supergfxctl' and h.read_gpu_pending_action() != h.PENDING_NONE:
            raise RuntimeError('The graphics transition is pending or could not be verified. Finish any logout or reboot, then refresh and retry.')
        other = 'supergfxctl' if target == 'cardwire' else 'cardwire'
        readers = {'supergfxctl': h.read_supergfxd_state, 'cardwire': h.read_cardwired_state}
        setters = {'supergfxctl': h.set_supergfxd_running, 'cardwire': h.set_cardwired_running}
        snapshots = {name: read() for name, read in readers.items()}
        for name, state in snapshots.items():
            if not state.get('has_unit'):
                raise RuntimeError(name + ' service is not installed. Run the installer first.')
            if (state.get('raw_active') not in ('active', 'inactive', 'failed')
                    or state.get('raw_enabled') not in ('enabled', 'enabled-runtime', 'disabled', 'masked', 'masked-runtime')):
                raise RuntimeError(name + ' service state could not be verified; refresh and retry.')
        if all(state['active'] for state in snapshots.values()):
            raise RuntimeError('Both graphics managers are running. Stop one in System services before switching.')

        def set_verified(name, running):
            ok, message = setters[name](running=running)
            if not ok:
                raise RuntimeError(message or ('Could not configure ' + name))
            state = readers[name]()
            active = state.get('raw_active')
            enabled = state.get('raw_enabled')
            if ((running and (active != 'active' or enabled not in ('enabled', 'enabled-runtime')))
                    or (not running and (active not in ('inactive', 'failed') or enabled not in ('masked', 'masked-runtime')))):
                raise RuntimeError(name + ' service state could not be verified.')

        def restore(name):
            saved = snapshots[name]
            ok, message = h.run_helper('graphics_restore', name, saved['raw_enabled'], int(saved['active']), timeout=60)
            if not ok:
                raise RuntimeError(message or ('Could not restore ' + name))
            state = readers[name]()
            if (state.get('raw_active') not in (('active',) if saved['active'] else ('inactive', 'failed'))
                    or state.get('raw_enabled') != saved['raw_enabled']):
                raise RuntimeError(name + ' recovery state could not be verified.')

        try:
            set_verified(other, False)
            set_verified(target, True)
            _save_backend(target)
        except Exception as error:
            recovery = []
            try:
                restore(target)
            except Exception as rollback_error:
                recovery.append(str(rollback_error))
            # Never restart the other manager unless target recovery is verified.
            if not recovery:
                try:
                    restore(other)
                except Exception as rollback_error:
                    recovery.append(str(rollback_error))
            suffix = (' Recovery needs attention: ' + '; '.join(recovery)) if recovery else ' Previous service settings restored; backend selection retained.'
            raise RuntimeError(str(error) + suffix) from error
        return 'Graphics backend switched to ' + target
