// ROG Control's existing DBusMenu, presented as native shell profile tiles.
// The shell keeps ownership of placement, system colours, blur and dismissal.
import Clutter from 'gi://Clutter';
import St from 'gi://St';
import Gio from 'gi://Gio';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const profiles = new Map([
    ['Quiet', ['rogcontrol-quiet-symbolic', 'Quiet']],
    ['Balanced Power', ['rogcontrol-balanced-power-symbolic', 'Balanced\nPower']],
    ['Balanced Performance', ['rogcontrol-balanced-performance-symbolic', 'Balanced\nPerformance']],
    ['Performance', ['rogcontrol-performance-symbolic', 'Performance']],
]);

function icon(name, size = 20) {
    if (name.startsWith('rogcontrol-')) {
        const file = Gio.File.new_for_uri(import.meta.url).get_parent()
            .get_child('rogcontrol-icons').get_child(`${name}.svg`);
        return new St.Icon({gicon: new Gio.FileIcon({file}), icon_size: size});
    }
    return new St.Icon({icon_name: name, icon_size: size});
}

// These actors only arrange children; ordinary menu-item hover styles must
// never paint a whole section (including the noninteractive app header).
function container() {
    const row = new PopupMenu.PopupBaseMenuItem({reactive: true, activate: false,
        hover: false, can_focus: false});
    row.track_hover = false;
    row.remove_style_class_name('popup-menu-item');
    row.add_style_class_name('rogcontrol-menu-row');
    return row;
}

export function buildRogControlMenu(tray, layout, menu) {
    if (tray._proxy?.get_cached_property('Id')?.deep_unpack() !== 'ROG Control tray')
        return false;
    const entries = layout[2].map(child => {
        const [id, props] = child.deep_unpack();
        return {id, label: (props.label?.deep_unpack() || '').replace(/_/g, ''),
            enabled: props.enabled?.deep_unpack() ?? true,
            visible: props.visible?.deep_unpack() ?? true,
            checked: props['toggle-state']?.deep_unpack() === 1};
    }).filter(entry => entry.visible);
    const tiles = entries.filter(entry => profiles.has(entry.label));
    const open = entries.find(entry => entry.label === 'Show window');
    const quit = entries.find(entry => entry.label === 'Quit');
    // Leave unfamiliar menu versions to the ordinary renderer, preserving actions.
    if (!tiles.length || !open || !quit)
        return false;

    const activate = entry => {
        menu.close();
        tray._activateMenuItem(entry.id, entry.label);
    };
    const header = container();
    header.add_style_class_name('rogcontrol-menu-header');
    header.add_child(new St.Icon({icon_name: 'rogcontrol', icon_size: 28}));
    const titles = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL});
    titles.add_child(new St.Label({text: 'ROG Control', style_class: 'rogcontrol-menu-title'}));
    let current = tiles.find(entry => entry.checked)?.label;
    if (!current) {
        const tooltip = tray._proxy?.get_cached_property('ToolTip')?.deep_unpack();
        current = tooltip?.[2]?.split(' — ')[1];
    }
    titles.add_child(new St.Label({text: current || 'Custom profile',
        style_class: 'rogcontrol-menu-subtitle'}));
    header.add_child(titles);

    const row = container();
    const buttons = new St.BoxLayout({x_expand: true,
        style_class: 'rogcontrol-menu-tiles'});
    buttons.layout_manager.homogeneous = true;
    for (const entry of tiles) {
        const [symbol, label] = profiles.get(entry.label);
        const button = new St.Button({can_focus: true, reactive: entry.enabled,
            accessible_name: entry.label, style_class: 'rogcontrol-menu-tile',
            toggle_mode: true, checked: entry.checked, x_expand: true});
        const content = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL,
            x_align: Clutter.ActorAlign.CENTER});
        content.add_child(icon(symbol));
        content.add_child(new St.Label({text: label, x_align: Clutter.ActorAlign.CENTER,
            style_class: 'rogcontrol-menu-tile-label'}));
        button.set_child(content);
        button.connect('clicked', () => activate(entry));
        buttons.add_child(button);
    }
    row.add_child(buttons);
    const separator = new PopupMenu.PopupSeparatorMenuItem();

    const footer = container();
    footer.add_style_class_name('rogcontrol-menu-footer');
    const actions = new St.BoxLayout({x_expand: true, x_align: Clutter.ActorAlign.CENTER,
        style_class: 'rogcontrol-menu-actions'});
    for (const [entry, symbol, label] of [[open, 'rogcontrol-open-app-symbolic', 'Open ROG Control'],
        [quit, 'system-shutdown-symbolic', 'Quit ROG Control']]) {
        const button = new St.Button({can_focus: true, reactive: entry.enabled,
            accessible_name: label, style_class: 'rogcontrol-menu-action'});
        button.set_child(icon(symbol, 16));
        button.connect('clicked', () => activate(entry));
        actions.add_child(button);
    }
    footer.add_child(actions);
    // Publish only after every actor was built successfully.
    for (const item of [header, row, separator, footer])
        menu.addMenuItem(item);
    return true;
}
