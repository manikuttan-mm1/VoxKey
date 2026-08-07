/* VoxKey top-bar indicator.
 *
 * The daemon cannot draw anything itself: GNOME's Mutter does not implement
 * wlr-layer-shell, so there is no way for an outside process to place an
 * overlay on screen without stealing focus. A shell extension is the only
 * native surface available, so the daemon publishes its state to a file in
 * $XDG_RUNTIME_DIR and this watches it.
 *
 * A file, not D-Bus, deliberately: it survives either side restarting in any
 * order, needs no service activation, and if the daemon is killed the stale
 * state is a single line to reason about (we hide on anything unknown).
 *
 * Invisible when idle, per the UX plan: nothing on screen until you speak.
 */

import GObject from 'gi://GObject';
import St from 'gi://St';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const STATES = {
    listening: {icon: 'audio-input-microphone-symbolic', label: 'Listening',
                style: 'color: #e01b24;'},
    thinking:  {icon: 'view-refresh-symbolic', label: 'Polishing',
                style: 'color: #3584e4;'},
    typing:    {icon: 'input-keyboard-symbolic', label: '',
                style: 'color: #2ec27e;'},
    error:     {icon: 'dialog-warning-symbolic', label: 'Mic problem',
                style: 'color: #f5c211;'},
    cancelled: {icon: 'edit-copy-symbolic', label: 'Copied (window changed)',
                style: 'color: #f66151;'},
    restored:  {icon: 'input-keyboard-symbolic',
                label: 'Typed into original window',
                style: 'color: #f66151;'},
};

// States that clear themselves rather than sit in the top bar forever.
// Silent by design (no beep) - self-dismissing instead of demanding a
// click, since the whole point is not to interrupt whatever you switched
// to. Long enough to notice, short enough to not linger.
const SELF_DISMISS_STATES = new Set(['cancelled', 'restored']);
const NOTICE_DISPLAY_SECONDS = 6;

// Lets the daemon ask "what window is focused right now?" and, when focus
// moved away mid-dictation, ask to hand keyboard focus back to the original
// window so the transcript can still land there - the opposite direction
// from the state file above, so a request/reply D-Bus call fits better:
// gnome-shell is already a long-lived service on the session bus, and this
// extension runs inside it, so exporting these methods costs no extra
// service activation. Window title is deliberately not exposed here: it
// routinely carries sensitive content, and only the id is ever compared.
const VoxKeyDBusIface = `
<node>
  <interface name="org.gnome.Shell.Extensions.VoxKey">
    <method name="GetFocusedWindow">
      <arg type="t" direction="out" name="id"/>
      <arg type="s" direction="out" name="wm_class"/>
    </method>
    <method name="FocusWindow">
      <arg type="t" direction="in" name="id"/>
      <arg type="b" direction="out" name="success"/>
    </method>
  </interface>
</node>`;

const Indicator = GObject.registerClass(
class VoxKeyIndicator extends PanelMenu.Button {
    _init() {
        // menuAlignment 0, no menu: this is a status light, not a button.
        super._init(0.0, 'VoxKey', true);
        this._box = new St.BoxLayout({style_class: 'panel-status-menu-box'});
        this._icon = new St.Icon({style_class: 'system-status-icon'});
        this._label = new St.Label({
            y_align: 2 /* CENTER */,
            style: 'margin-left: 4px;',
        });
        this._box.add_child(this._icon);
        this._box.add_child(this._label);
        this.add_child(this._box);
        this.hide();
    }

    setState(state) {
        if (this._cancelTimeoutId) {
            GLib.source_remove(this._cancelTimeoutId);
            this._cancelTimeoutId = null;
        }
        const s = STATES[state];
        if (!s) {
            this.hide();
            return;
        }
        this._icon.icon_name = s.icon;
        this._icon.style = s.style;
        this._label.text = s.label;
        this._label.visible = s.label.length > 0;
        this.show();

        if (SELF_DISMISS_STATES.has(state)) {
            this._cancelTimeoutId = GLib.timeout_add_seconds(
                GLib.PRIORITY_DEFAULT, NOTICE_DISPLAY_SECONDS, () => {
                    this._cancelTimeoutId = null;
                    this.hide();
                    return GLib.SOURCE_REMOVE;
                });
        }
    }

    destroy() {
        if (this._cancelTimeoutId) {
            GLib.source_remove(this._cancelTimeoutId);
            this._cancelTimeoutId = null;
        }
        super.destroy();
    }
});

export default class VoxKeyExtension extends Extension {
    enable() {
        this._indicator = new Indicator();
        Main.panel.addToStatusArea('voxkey', this._indicator, 0, 'right');

        this._dbusImpl = Gio.DBusExportedObject.wrapJSObject(
            VoxKeyDBusIface, this);
        this._dbusImpl.export(Gio.DBus.session,
            '/org/gnome/Shell/Extensions/VoxKey');

        const dir = GLib.get_user_runtime_dir();
        this._file = Gio.File.new_for_path(`${dir}/voxkey.state`);
        this._monitor = this._file.monitor_file(Gio.FileMonitorFlags.NONE,
                                                null);
        this._monitorId = this._monitor.connect('changed',
            () => this._read());
        this._read();
    }

    GetFocusedWindow() {
        const win = global.display.focus_window;
        if (!win)
            return [0, ''];
        return [win.get_id(), win.get_wm_class() ?? ''];
    }

    // focus(), not activate(): activate() also un-minimizes, raises, and
    // switches workspace - visibly yanking the screen to whatever you were
    // dictating into. focus() only hands it keyboard input, so the redirect
    // is invisible unless that window happens to already be on top.
    FocusWindow(id) {
        const win = global.get_window_actors()
            .map(actor => actor.meta_window)
            .find(w => w.get_id() === id);
        if (!win)
            return false;
        win.focus(global.get_current_time());
        return true;
    }

    _read() {
        let state = 'idle';
        try {
            const [ok, bytes] = this._file.load_contents(null);
            if (ok)
                state = new TextDecoder().decode(bytes).trim();
        } catch (e) {
            state = 'idle';          // no file yet, or daemon not running
        }
        this._indicator?.setState(state);
    }

    disable() {
        if (this._monitor) {
            this._monitor.disconnect(this._monitorId);
            this._monitor.cancel();
            this._monitor = null;
        }
        this._dbusImpl?.unexport();
        this._dbusImpl = null;
        this._indicator?.destroy();
        this._indicator = null;
        this._file = null;
    }
}
