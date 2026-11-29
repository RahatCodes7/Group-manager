import unittest
from user_errors import friendly_error


class FriendlyErrorTests(unittest.TestCase):
    def test_common_errors_have_actionable_messages(self):
        for error, expected in [
            ('Bad Request: not enough rights', 'admin rights'),
            ('Bad Request: message to delete not found', 'already have been deleted'),
            ('Too Many Requests: retry after 5', 'wait'),
            ('Bad Request: chat not found', 'chat ID'),
            ('connection timed out', 'connection'),
        ]:
            with self.subTest(error=error):
                self.assertIn(expected, friendly_error(Exception(error)))

    def test_unknown_error_does_not_expose_details(self):
        self.assertNotIn('secret-token', friendly_error(Exception('secret-token')))


if __name__ == '__main__':
    unittest.main()
