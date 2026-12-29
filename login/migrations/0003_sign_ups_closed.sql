-- The switch that closes signing up. Closed while there is a row.
create table "login_sign_ups_closed" ("id" text not null primary key, "since" date not null);
