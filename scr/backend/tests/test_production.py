import secrets
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError

from app import main
from app.database import User, SavedTrip
from app.settings import read_settings
from app.services.trip_routes import _make_leg, _totals


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(APP_ENV='production', JWT_SECRET_KEY=secrets.token_urlsafe(40),
                        GEMINI_API_KEY=secrets.token_hex(),
                        DATABASE_URL=f'mysql+pymysql://travel:{secrets.token_hex()}@db/project')

    def test_same_origin(self):
        url, origins, production = read_settings(self.env)
        self.assertTrue(production)
        self.assertEqual(url.username, 'travel')
        self.assertEqual(origins, [])

    def test_staging_uses_hosted_guards(self):
        env = dict(self.env, APP_ENV='staging', CORS_ORIGINS='https://app.example.org')
        _, origins, hosted = read_settings(env)
        self.assertTrue(hosted)
        self.assertEqual(origins, ['https://app.example.org'])
        for key in ('JWT_SECRET_KEY', 'DATABASE_URL', 'GEMINI_API_KEY'):
            with self.assertRaises(RuntimeError):
                read_settings(dict(env, **{key: ''}))

    def test_remote_mysql_requires_verified_tls(self):
        import ssl
        from app.database import connection_options
        url, _, hosted = read_settings(self.env)
        with patch.dict('os.environ', MYSQL_SSL_CA=''):
            context = connection_options(url, hosted)['ssl']
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_required(self):
        for key in ('JWT_SECRET_KEY', 'GEMINI_API_KEY', 'DATABASE_URL'):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                read_settings(dict(self.env, **{key: ''}))

    def test_database(self):
        for url in (self.env['DATABASE_URL'].replace('travel:', 'root:'),
                    'mysql+pymysql://travel:@db/project', self.env['DATABASE_URL']+'?user=root'):
            with self.assertRaises(RuntimeError):
                read_settings(dict(self.env, DATABASE_URL=url))

    def test_secret_and_origins(self):
        for overrides in [dict(JWT_SECRET_KEY='x'*64), dict(CORS_ORIGINS='*'),
                          dict(CORS_ORIGINS='http://example.org'), dict(APP_ENV='prod')]:
            with self.assertRaises(RuntimeError):
                read_settings(self.env | overrides)

    def test_missing_meal_points(self):
        legs = [_make_leg(1, 'local', {'id': i}, {'id': i+1}) for i in range(4)]
        self.assertEqual(_totals(legs)['unknown_legs'], 4)
        self.assertIsNone(_totals(legs)['distance_km'])


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql('PRAGMA foreign_keys=ON')
            User.__table__.create(conn)
            SavedTrip.__table__.create(conn)
        self.session = sessionmaker(engine)
        self.enterContext(patch.object(main, 'SessionLocal', self.session))
        with self.session.begin() as s:
            for i in (1, 2):
                s.add(User(id=i, full_name='Test', email=str(i), password_hash='unused'))
            for i in range(3):
                s.add(SavedTrip(destination='', payload='{}'))

    def test_hidden_legacy_and_other_owner(self):
        tid = main.save_trip(main.SaveInput(itinerary={'trip_route': {'legs': [{'day': 1}]}}), 1)['id']
        self.assertEqual([t['id'] for t in main.list_trips(1)], [tid])
        self.assertEqual(main.list_trips(2), [])
        for i in (1, 2, 3, tid):
            for fn in (main.get_trip, main.delete_trip):
                with self.assertRaises(main.HTTPException) as caught:
                    fn(i, 2)
                self.assertEqual(caught.exception.status_code, 404)
        with self.session() as s:
            self.assertEqual(s.query(SavedTrip).count(), 4)

    def test_fk(self):
        with self.assertRaises(IntegrityError), self.session.begin() as s:
            s.add(SavedTrip(user_id=99, destination='', payload='{}'))
