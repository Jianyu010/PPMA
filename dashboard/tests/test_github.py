"""The GitHub client's failure classification (#1468): a cut-off read is retried."""
import http.client
import unittest
from unittest.mock import patch

from gsb.github import GitHub, GitHubError


class TruncatedReadTests(unittest.TestCase):
    """A response that ends early must look like a bad link, not crash the caller."""

    def error_for(self, raised):
        gh = GitHub('test-credential', timeout=10)
        with patch('gsb.github.urllib.request.urlopen', side_effect=raised):
            with self.assertRaises(GitHubError) as caught:
                gh.get('/repos/o/r/actions/runs')
        return caught.exception

    def test_a_truncated_body_is_a_network_failure(self):
        # A large run list can end mid-body; history_sync retries this kind and gives up
        # cleanly on any other.
        error = self.error_for(http.client.IncompleteRead(b'partial', 100))
        self.assertEqual(error.kind, 'network')

    def test_a_dropped_connection_is_a_network_failure(self):
        self.assertEqual(self.error_for(ConnectionResetError('reset')).kind, 'network')

    def test_the_error_names_no_credential(self):
        error = self.error_for(ConnectionResetError('reset'))
        self.assertNotIn('test-credential', error.message)
        self.assertNotIn('test-credential', error.url)


if __name__ == '__main__':
    unittest.main()
