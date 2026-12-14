"""Native menu preserves actions, system styling and other applications."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from rogcontrol.status_tray_compat import transform_js, transform_css, HOOK, CALL

ASSETS = Path(__file__).resolve().parents[1] / 'rogcontrol/gnome-tray'


class NativeTrayTests(unittest.TestCase):
    def test_ensure_restores_layout_after_host_update_and_never_raises(self):
        import tempfile
        from unittest import mock
        from rogcontrol import status_tray_compat as compat
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {'XDG_STATE_HOME': tmp}):
            ext = Path(tmp) / 'ext'
            ext.mkdir()
            self.assertFalse(compat.ensure(ext, ASSETS))  # host not installed
            pristine = 'x\n' + HOOK + '        original();\n    }\n'
            (ext / 'extension.js').write_text(pristine)
            (ext / 'stylesheet.css').write_text('theme')
            self.assertTrue(compat.ensure(ext, ASSETS))
            self.assertIn(CALL, (ext / 'extension.js').read_text())
            self.assertTrue((ext / 'rogcontrolMenu.js').exists())
            self.assertFalse(compat.ensure(ext, ASSETS))  # already applied
            (ext / 'extension.js').write_text(pristine)  # host update wipes it
            (ext / 'stylesheet.css').write_text('theme')
            self.assertTrue(compat.ensure(ext, ASSETS))
            (ext / 'extension.js').write_text('renderer rewritten')
            self.assertFalse(compat.ensure(ext, ASSETS))
            self.assertEqual((ext / 'extension.js').read_text(), 'renderer rewritten')

    def test_patch_and_remove_preserve_other_customisations(self):
        source = 'other source\n' + HOOK + '        original();\n    }\n'
        changed = transform_js(source)
        self.assertIn(HOOK + CALL, changed)
        self.assertEqual(transform_js(changed), changed)
        self.assertEqual(transform_js(changed + '// other edit\n', True), source + '// other edit\n')
        css = transform_css('theme', 'layout')
        self.assertEqual(transform_css(css, 'layout'), css)
        self.assertEqual(transform_css(css + 'other', '', True), 'themeother')
        with self.assertRaises(ValueError):
            transform_js('unknown renderer')

    @unittest.skipUnless(shutil.which('node'), 'node needed for shell JS fixture')
    def test_native_tiles_show_active_profile_and_dispatch_original_actions(self):
        source = (ASSETS / 'rogcontrolMenu.js').read_text()
        source = '\n'.join(line for line in source.splitlines() if not line.startswith('import '))
        native_properties = None
        typelib_dirs = [Path('/usr/lib/gnome-shell'), *Path('/usr/lib').glob('mutter-*')]
        if shutil.which('gjs') and (typelib_dirs[0] / 'St-51.typelib').exists():
            env = dict(os.environ, GI_TYPELIB_PATH=':'.join(map(str, typelib_dirs)),
                       LD_LIBRARY_PATH=':'.join(map(str, typelib_dirs)))
            probe = subprocess.run(['gjs', '-c',
                'const St=imports.gi.St; print(JSON.stringify(Object.fromEntries('
                '["Icon","BoxLayout","Label","Button"].map(name=>'
                '[name,St[name].list_properties().map(p=>p.name)]))));'],
                env=env, capture_output=True, text=True, check=True)
            native_properties = json.loads(probe.stdout)
        script = 'const nativeProperties = ' + json.dumps(native_properties) + ';\n' + '''
class Actor {
 constructor(props={}) {Object.assign(this,props);this.children=[];this.handlers={};}
 add_child(child){this.children.push(child);}
 set_child(child){this.children=[child];}
 connect(name,handler){this.handlers[name]=handler;}
 add_style_class_name(name){this.style_class=name;}
 remove_style_class_name(name){this.removed_class=name;}
}
class BoxLayout extends Actor {
 constructor(props={}) {
  if ('homogeneous' in props) throw Error('St.BoxLayout has no homogeneous property');
  super(props); this.layout_manager={homogeneous:false};
 }
}
function nativeActor(name, Base=Actor) {
 return class extends Base {
  constructor(props={}) {
   if(nativeProperties)for(const key of Object.keys(props)) {
    if(!nativeProperties[name].includes(key.replaceAll('_','-')))
     throw Error(`Invalid St.${name} property: ${key}`);
   }
   super(props);
  }
 };
}
const St={Icon:nativeActor('Icon'),BoxLayout:nativeActor('BoxLayout',BoxLayout),
 Label:nativeActor('Label'),Button:nativeActor('Button')};
const Clutter={Orientation:{VERTICAL:1},ActorAlign:{CENTER:1}};
const file={get_parent(){return this;},get_child(){return this;}};
const Gio={FileIcon:Actor,File:{new_for_uri:()=>file}};
const PopupMenu={PopupBaseMenuItem:Actor,PopupSeparatorMenuItem:Actor};
''' + source + '''
const variant=x=>({deep_unpack:()=>x});
const entries=['Show window','Quiet','Balanced Power','Balanced Performance','Performance','Quit'];
const layout=[0,{},entries.map((label,id)=>variant([id,{label:variant(label),
 'toggle-state':variant(label==='Balanced Power'?1:0)},[]]))];
const calls=[];
const tray={_proxy:{get_cached_property:key=>variant(key==='Id'?'ROG Control tray':null)},
 _activateMenuItem:(id,label)=>calls.push([id,label])};
const menu={items:[],addMenuItem(item){this.items.push(item);},close(){this.closed=true;}};
if(!buildRogControlMenu(tray,layout,menu))throw Error('did not replace menu');
if(calls.length)throw Error('render applied a profile');
for(const i of [0,1,3]) {
 const row=menu.items[i];
 if(row.track_hover !== false || row.removed_class !== 'popup-menu-item')
  throw Error('container still has menu hover styling');
}
const buttons=menu.items[1].children[0].children;
if(buttons.length!==4 || !buttons[1].checked || buttons[0].checked)throw Error('selection');
buttons[3].handlers.clicked();
const footer=menu.items[3].children[0].children;
footer[0].handlers.clicked();footer[1].handlers.clicked();
if(JSON.stringify(calls)!==JSON.stringify([[4,'Performance'],[0,'Show window'],[5,'Quit']]))throw Error('actions');
if(!menu.closed)throw Error('not dismissed');
tray._proxy.get_cached_property=()=>variant('Discord');
if(buildRogControlMenu(tray,layout,menu))throw Error('changed another application');
'''
        result = subprocess.run(['node', '--input-type=module', '-e', script],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
