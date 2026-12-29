-- Tries with a wrong password in the last hour (guesses in src/auth.js). `who` is a hash, not a name.
create table "login_guess" ("id" text not null primary key, "who" text not null, "since" date not null);

create index "login_guess_who_idx" on "login_guess" ("who");

create index "login_guess_since_idx" on "login_guess" ("since");
