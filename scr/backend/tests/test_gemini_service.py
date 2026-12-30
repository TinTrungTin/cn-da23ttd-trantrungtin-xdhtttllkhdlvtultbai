import unittest
from unittest.mock import Mock, call, patch

import requests
from fastapi import HTTPException

from app.services.ai_service import (
    GeminiModelUnavailable,
    _generate_gemini_content,
    _request_gemini_content,
    generate,
)
from app.services.api_budget import itinerary_api_budget

from tests.support import OfflineTestCase


def response(status_code, payload):
    result = Mock()
    result.status_code = status_code
    result.json.return_value = payload
    return result


class GeminiServiceTests(OfflineTestCase):
    def test_fallback_model_404_is_handled_as_unavailable_without_extra_request(self):
        model_list = response(200, {'models': [{
            'name': 'models/gemini-2.5-flash-lite', 'supportedGenerationMethods': ['generateContent'],
        }]})
        with (
            itinerary_api_budget() as budget,
            patch('app.services.ai_service.requests.post', side_effect=[
                response(503, {}), response(503, {}), response(404, {}),
            ]) as post,
            patch('app.services.ai_service.requests.get', return_value=model_list),
            patch('app.services.ai_service.time.sleep'),
            self.assertRaises(HTTPException) as raised,
        ):
            _generate_gemini_content('primary-model', 'key', 'prompt')
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(budget.calls['gemini'], 4)

    def test_missing_api_key_does_not_return_a_sample_itinerary(self):
        with patch.dict('os.environ', {'GEMINI_API_KEY': ''}):
            with self.assertRaises(HTTPException) as raised:
                generate(None)

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn('chưa được cấu hình', raised.exception.detail)

    def test_retries_temporary_server_errors_with_exponential_backoff(self):
        success = response(200, {'candidates': []})
        with (
            patch(
                'app.services.ai_service.requests.post',
                side_effect=[
                    response(503, {'error': {'status': 'UNAVAILABLE'}}),
                    response(503, {'error': {'status': 'UNAVAILABLE'}}),
                    success,
                ],
            ) as post,
            patch('app.services.ai_service.time.sleep') as sleep,
        ):
            result = _request_gemini_content('primary-model', 'key', 'prompt')

        self.assertIs(result, success.json.return_value)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(
            sleep.call_args_list,
            [call(1), call(2)],
        )

    def test_switches_to_available_fallback_after_primary_retries(self):
        success = response(200, {'candidates': [{'content': {}}]})
        model_list = response(
            200,
            {
                'models': [
                    {
                        'name': 'models/gemini-2.5-flash-lite',
                        'supportedGenerationMethods': ['generateContent'],
                    },
                    {
                        'name': 'models/gemini-2.5-pro-preview-tts',
                        'supportedGenerationMethods': ['generateContent'],
                    },
                ]
            },
        )
        with (
            patch(
                'app.services.ai_service.requests.post',
                side_effect=[
                    response(503, {'error': {'status': 'UNAVAILABLE'}}),
                    response(503, {'error': {'status': 'UNAVAILABLE'}}),
                    response(503, {'error': {'status': 'UNAVAILABLE'}}),
                    response(503, {'error': {'status': 'UNAVAILABLE'}}),
                    success,
                ],
            ) as post,
            patch(
                'app.services.ai_service.requests.get',
                return_value=model_list,
            ) as get,
            patch('app.services.ai_service.time.sleep') as sleep,
        ):
            result = _generate_gemini_content(
                'primary-model', 'key', 'prompt'
            )

        self.assertIs(result, success.json.return_value)
        self.assertEqual(post.call_count, 5)
        self.assertEqual(
            post.call_args_list[-1].args[0],
            'https://generativelanguage.googleapis.com/'
            'v1beta/models/gemini-2.5-flash-lite:generateContent',
        )
        self.assertEqual(get.call_count, 1)
        self.assertEqual(sleep.call_args_list, [call(1), call(2), call(4)])

    def test_model_not_found_uses_only_a_supported_available_fallback(self):
        success = response(200, {'candidates': []})
        model_list = response(
            200,
            {
                'models': [
                    {
                        'name': 'models/gemini-2.5-pro-preview-tts',
                        'supportedGenerationMethods': ['generateContent'],
                    },
                    {
                        'name': 'models/gemini-2.5-flash-lite',
                        'supportedGenerationMethods': ['generateContent'],
                    },
                ]
            },
        )
        with (
            patch(
                'app.services.ai_service.requests.post',
                side_effect=[
                    response(404, {'error': {'status': 'NOT_FOUND'}}),
                    success,
                ],
            ) as post,
            patch(
                'app.services.ai_service.requests.get',
                return_value=model_list,
            ),
        ):
            result = _generate_gemini_content(
                'missing-model', 'key', 'prompt'
            )

        self.assertIs(result, success.json.return_value)
        self.assertIn('gemini-2.5-flash-lite:generateContent', post.call_args.args[0])

    def test_api_key_quota_model_and_timeout_errors_are_distinguished(self):
        cases = (
            (
                response(403, {'error': {'status': 'PERMISSION_DENIED'}}),
                502,
                'chưa được cấp quyền',
            ),
            (
                response(429, {'error': {'status': 'RESOURCE_EXHAUSTED'}}),
                429,
                'hết hạn mức',
            ),
        )
        for result, status, message in cases:
            with self.subTest(status=status):
                with patch(
                    'app.services.ai_service.requests.post',
                    return_value=result,
                ):
                    with self.assertRaises(HTTPException) as raised:
                        _request_gemini_content('model', 'key', 'prompt')
                self.assertEqual(raised.exception.status_code, status)
                self.assertIn(message, raised.exception.detail)

        with patch(
            'app.services.ai_service.requests.post',
            return_value=response(404, {'error': {'status': 'NOT_FOUND'}}),
        ):
            with self.assertRaises(GeminiModelUnavailable):
                _request_gemini_content('model', 'key', 'prompt')

        with (
            patch(
                'app.services.ai_service.requests.post',
                side_effect=requests.Timeout,
            ),
            patch('app.services.ai_service.time.sleep'),
        ):
            with self.assertRaises(HTTPException) as raised:
                _request_gemini_content('model', 'key', 'prompt')

        self.assertEqual(raised.exception.status_code, 504)
        self.assertIn('quá lâu', raised.exception.detail)


if __name__ == '__main__':
    unittest.main()
