from unittest.mock import patch

from django.test import SimpleTestCase

from infra import netscan, probes


class ProbeAnswerTests(SimpleTestCase):
    def answers(self, table):
        return patch('infra.probes.exchange',
                     side_effect=lambda address, port, request, secure: table.get((port, secure), (b'', '')))

    def test_a_page_a_camera_and_a_certificate_are_named(self):
        with self.answers({(32400, False): (b'HTTP/1.1 401 Unauthorized\r\nX-Plex-Protocol: 1.0\r\n\r\n', ''),
                           (554, False): (b'RTSP/1.0 200 OK\r\nServer: Camera RTSP\r\n\r\n', ''),
                           (443, True): (b'HTTP/1.1 200 OK\r\nServer: nginx\r\n\r\n<title> NAS </title>', 'nas.lan'),
                           (8443, True): (b'', 'device.lan')}):
            self.assertEqual(probes.identify('10.9.0.3', 32400), 'http Plex Media Server')
            self.assertEqual(probes.identify('10.9.0.3', 554), 'rtsp Camera RTSP')
            self.assertEqual(probes.identify('10.9.0.3', 443), 'https nginx NAS')
            self.assertEqual(probes.identify('10.9.0.3', 8443), 'tls device.lan')

    def test_a_tls_port_that_wants_a_name_is_still_https(self):
        refusal = b'HTTP/1.1 400 Bad Request\r\nServer: nginx\r\n\r\n<title>400 The plain HTTP request was sent to HTTPS port</title>'
        with self.answers({(443, False): (refusal, '')}):
            self.assertEqual(probes.identify('10.9.0.3', 443), 'https nginx')

    def test_a_silent_port_gets_only_a_marked_guess(self):
        with self.answers({}):
            self.assertEqual(probes.identify('10.9.0.3', 631), 'ipp printer?')
            self.assertEqual(probes.identify('10.9.0.3', 8000), '')
        with patch('infra.probes.exchange') as exchange:
            self.assertEqual(probes.identify('10.9.0.3', 515), 'lpd printer?')
        exchange.assert_not_called()

    def test_a_guess_does_not_replace_what_nerva_saw(self):
        with patch('shutil.which', return_value='/usr/local/bin/nerva'), \
                patch('infra.netscan.probe', side_effect=lambda target: target[1] in (445, 631)), \
                patch('infra.netscan.fingerprint', side_effect=lambda p, target, g, d: 'smb' if target[1] == 445 else None), \
                patch('infra.probes.exchange', return_value=(b'', '')):
            found, why = netscan.services(['10.9.0.3'])
        self.assertEqual(found['10.9.0.3'], ['445/tcp smb', '631/tcp ipp printer?'])
        self.assertEqual(why, '1 of 2 open port(s) not identified')
