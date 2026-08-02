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
};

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
    }
});

export default class VoxKeyExtension extends Extension {
    enable() {
        this._indicator = new Indicator();
        Main.panel.addToStatusArea('voxkey', this._indicator, 0, 'right');

        const dir = GLib.get_user_runtime_dir();
        this._file = Gio.File.new_for_path(`${dir}/voxkey.state`);
        this._monitor = this._file.monitor_file(Gio.FileMonitorFlags.NONE,
                                                null);
        this._monitorId = this._monitor.connect('changed',
            () => this._read());
        this._read();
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
        this._indicator?.destroy();
        this._indicator = null;
        this._file = null;
    }
}
