from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import jwt
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app import main
from app.routers import auth


class AcceptanceTests(TestCase):
    @patch.dict('os.environ', JWT_SECRET_KEY='')
    def test_missing_secret_fails_closed(self):
        with self.assertRaises(HTTPException) as caught:
            auth.create_access_token(1)
        self.assertEqual(caught.exception.status_code, 503)

    def test_blank_registration(self):
        for name, password in [('   ', 'a' * 10), ('Test', ' ' * 8)]:
            with self.assertRaises(ValidationError):
                auth.RegisterInput(full_name=name, email='test@example.org', password=password)

    @patch.object(auth, 'SessionLocal')
    def test_concurrent_duplicate_registration(self, session):
        db = session.return_value.__enter__.return_value
        db.scalar.return_value = None
        db.commit.side_effect = IntegrityError(None, None, Exception(1062, 'duplicate'))
        data = auth.RegisterInput(full_name='Test', email='test@example.org', password='test-only')
        with self.assertRaises(HTTPException) as caught:
            auth.register(data)
        self.assertEqual(caught.exception.status_code, 409)
        db.rollback.assert_called_once()

    @patch.dict('os.environ', JWT_SECRET_KEY='test-only-' * 5)
    def test_expired_missing_exp_wrong_signature_and_invalid_token(self):
        key = 'test-only-' * 5
        future = datetime.now(timezone.utc) + timedelta(minutes=2)
        for token in ['invalid', jwt.encode({'sub': '1'}, key),
                      jwt.encode({'sub': '1', 'exp': 1}, key),
                      jwt.encode({'sub': '1', 'exp': future}, 'other-test-only-' * 3)]:
            with self.assertRaises(HTTPException) as caught:
                main.get_current_user(SimpleNamespace(credentials=token))
            self.assertEqual(caught.exception.status_code, 401)

    @patch.object(main, 'SessionLocal')
    def test_empty_save_never_writes(self, session):
        for plan in [{}, {'days': [{'activities': []}]}, {'days': [None]}]:
            with self.assertRaises(HTTPException) as caught:
                main.save_trip(main.SaveInput(itinerary=plan), user_id=1)
            self.assertEqual(caught.exception.status_code, 422)
        session.assert_not_called()

    @patch.object(main, 'SessionLocal')
    def test_unreadable_saved_payload(self, session):
        session.return_value.__enter__.return_value.scalar.return_value.payload = 'zlib:broken'
        with self.assertRaises(HTTPException) as caught:
            main.get_trip(1, user_id=1)
        self.assertEqual(caught.exception.status_code, 422)
