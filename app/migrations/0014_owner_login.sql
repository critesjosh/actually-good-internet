-- Whose login has the account 'owner', where there is a login (see "Login" in docs/editions.md).
-- Only adds a table. At most one row. Every other login has an account of its own.
CREATE TABLE owner_login (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    user_id TEXT NOT NULL,          -- login_user.id
    created_at TEXT NOT NULL
);
