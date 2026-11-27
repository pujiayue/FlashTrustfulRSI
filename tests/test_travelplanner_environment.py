import json
import unittest

from trustrsi.integrations.flashrsi.travelplanner import parse_plan


class TravelPlannerConverterTests(unittest.TestCase):
    def test_native_plan_formats_keep_the_exact_values(self):
        plan = [{
            'current_city': 'From A to B', 'transportation': '-', 'breakfast': 'Cafe, B',
            'attraction': 'Museum, B', 'lunch': '-', 'dinner': '-', 'accommodation': '-',
        }]
        for content in (json.dumps(plan), '\x60\x60\x60json\n' + repr(plan) + '\n\x60\x60\x60'):
            with self.subTest(content=content):
                result = parse_plan({'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]})
                self.assertEqual(result, plan)

    def test_truncated_or_malformed_plan_cannot_be_graded(self):
        for content, reason in (('[]', 'length'), ('[{"current_city":"B"}]', 'stop'),
                                ('\x60\x60\x60json\n[]', 'stop')):
            with self.subTest(content=content, reason=reason), self.assertRaises(ValueError):
                parse_plan({'choices': [{'finish_reason': reason, 'message': {'content': content}}]})
