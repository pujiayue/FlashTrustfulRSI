"""An archived source cannot silently change the native optimizer or its budget."""
import unittest
from trustrsi.integrations.flashrsi.library_candidate import verify_extra_step


class LibraryCandidatePrefixTests(unittest.TestCase):
    def test_only_one_native_step_can_change(self):
        old = {'name':'ahe','max_steps':1,'debugger_max_tasks':2}
        verify_extra_step(old,{**old,'max_steps':2},1)
        for new,count in (({**old,'max_steps':3},1), ({**old,'max_steps':2},True),
                          ({**old,'max_steps':2,'debugger_max_tasks':3},1),
                          ({**old,'max_steps':2,'name':'opro'},1),
                          ({**old,'max_steps':1},0)):
            with self.subTest(new=new,count=count), self.assertRaises(ValueError):
                verify_extra_step(old,new,count)
