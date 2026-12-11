"""Tree export must respect limits before allocating directory contents."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app_core import generate_tree_string_safe


class TreeMemoryTests(unittest.TestCase):
    def test_wide_directory_stops_enumerating_at_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seen = []
            def entries(path):
                self.assertEqual(path, root)
                for number in range(10000):
                    seen.append(number)
                    yield root / f'file-{number:05}.txt'
            with patch.object(Path, 'iterdir', entries):
                result = generate_tree_string_safe(root, max_entries=3)
            self.assertEqual(len(seen), 4)
            self.assertIn('max 3 poster nådda', result)
            self.assertIn('file-00000.txt', result)
            self.assertNotIn('file-00003.txt', result)

    def test_hidden_and_ignored_entries_do_not_consume_visible_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.hidden').write_text('')
            (root / '.git').mkdir()
            (root / 'one.txt').write_text('')
            (root / 'two.txt').write_text('')
            result = generate_tree_string_safe(root, max_entries=2)
            self.assertIn('one.txt', result)
            self.assertIn('two.txt', result)
            self.assertNotIn('max 2 poster nådda', result)

    def test_depth_and_entry_limit_remain_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'nested').mkdir()
            (root / 'nested' / 'x.txt').write_text('')
            result = generate_tree_string_safe(root, max_depth=1, max_entries=10)
            self.assertIn('max djup 1 nått', result)
            self.assertNotIn('max 10 poster nådda', result)
