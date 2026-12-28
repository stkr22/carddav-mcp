#!/bin/sh
# Turns a fresh Baikal into an installed one with a single account, before Apache starts.
#
# The image runs /docker-entrypoint.d/*.sh in order: after 30- has created the database folder, before 40- fixes the
# file permissions. Seeding here rather than from the test runner means that no `docker exec` is needed, so the suite
# also runs inside the dev container. The web installer is avoided because it is several forms with CSRF tokens.
#
# The address books are not created here: the test bootstrap does that with MKCOL over the wire, as on Radicale.
set -eu

cat > /var/www/baikal/config/baikal.yaml <<'YAML'
database:
  backend: sqlite
  sqlite_file: /var/www/baikal/Specific/db/db.sqlite
system:
  configured_version: 0.10.1
  timezone: UTC
  # Without it, every CardDAV request answers 404.
  card_enabled: true
  cal_enabled: false
  invite_from: noreply@example.net
  # The other option is Digest, which this server does not implement.
  dav_auth_type: Basic
  auth_realm: BaikalDAV
  # Its presence marks the instance as installed; otherwise everything redirects to /admin/install/.
  admin_passwordhash: ADMIN_HASH
  base_uri: ""
YAML

php <<'PHP'
<?php
$user = 'integration';
$password = 'integration-not-a-secret';
$realm = 'BaikalDAV';

$config = '/var/www/baikal/config/baikal.yaml';
file_put_contents($config, str_replace('ADMIN_HASH', md5("admin:$realm:$password"), file_get_contents($config)));

$db = new PDO('sqlite:/var/www/baikal/Specific/db/db.sqlite');
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
// Only on an empty database: applying the schema twice fails when a container is restarted.
$seeded = $db->query("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")->fetch();
if ($seeded === false) {
    $db->exec(file_get_contents('/var/www/baikal/Core/Resources/Db/SQLite/db.sql'));
}
// digesta1 is md5(user:realm:password) under Basic as well. A wrong realm looks exactly like a wrong password.
$db->prepare('INSERT OR IGNORE INTO users (username, digesta1) VALUES (?, ?)')
    ->execute([$user, md5("$user:$realm:$password")]);
$db->prepare('INSERT OR IGNORE INTO principals (uri, email, displayname) VALUES (?, ?, ?)')
    ->execute(["principals/$user", 'integration@example.net', 'Integration']);
PHP
echo "35-seed.sh: account ready"
