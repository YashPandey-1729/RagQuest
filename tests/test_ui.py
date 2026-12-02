import os
import unittest
from unittest.mock import patch
from src.config import INDEX, ROOT


@unittest.skipUnless(INDEX.exists(), 'Run ingestion first')
class InterfaceTests(unittest.TestCase):
    def test_chat_and_workbench(self):
        from streamlit.testing.v1 import AppTest
        with patch.dict(os.environ, {'LLM_API_KEY': '', 'LLM_MODEL': '', 'LLM_PROVIDER': ''}):
            app = AppTest.from_file(str(ROOT / 'app.py')).run(timeout=30)
            self.assertEqual(len(app.exception), 0)
            app.chat_input[0].set_value('Who is Siddharth Kapoor?').run(timeout=30)
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(app.chat_message), 2)
            self.assertTrue(any('[SQL: employees:EMP-001]' in e.label for e in app.expander))
            next(b for b in app.button if b.label == 'Run query').click().run(timeout=30)
            self.assertEqual(len(app.exception), 0)
