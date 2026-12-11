import configparser
from pathlib import Path
import unittest


class DesktopIconThemeTests(unittest.TestCase):
    def test_launcher_uses_installed_theme_icon_name(self):
        root = Path(__file__).resolve().parents[1]
        desktop = configparser.ConfigParser(interpolation=None)
        desktop.read(root / 'rogcontrol/org.rogcontrol.RogControl.desktop')
        self.assertEqual(desktop['Desktop Entry']['Icon'], 'rogcontrol')
        self.assertIn('apps/rogcontrol.png', (root / 'rogcontrol/install.sh').read_text())
        self.assertTrue((root / 'rogcontrol/rogcontrol.png').is_file())
