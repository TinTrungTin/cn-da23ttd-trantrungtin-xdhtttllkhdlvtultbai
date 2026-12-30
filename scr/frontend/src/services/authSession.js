export function readAuthSession(storage) {
  if (!storage.getItem('access_token')) return null;

  let user = null;
  try {
    user = JSON.parse(storage.getItem('trip_user'));
  } catch {
    // Keep a token-only session usable if the cached profile is invalid.
  }
  return { user };
}

export function saveAuthSession(storage, { access_token, user }) {
  const previous = readAuthSession(storage);
  if (previous && previous.user?.id !== user.id) {
    storage.removeItem('tripResult');
  }
  const profile = { id: user.id, full_name: user.full_name };
  storage.setItem('access_token', access_token);
  storage.setItem('trip_user', JSON.stringify(profile));
  return { user: profile };
}

export function clearAuthSession(storage) {
  for (const key of ['access_token', 'trip_user', 'tripResult']) {
    storage.removeItem(key);
  }
}
