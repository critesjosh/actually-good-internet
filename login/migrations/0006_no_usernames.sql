-- People sign in by email address or with a provider. SQLite can't drop a unique column, so the two stay, empty.
-- A chosen username was also kept as the name; a name that Google or GitHub gave stays.
update "login_user" set "name" = '' where "name" in ("username", "displayUsername");
update "login_user" set "username" = null, "displayUsername" = null;
