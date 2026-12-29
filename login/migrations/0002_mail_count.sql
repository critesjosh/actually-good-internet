-- How many emails went to someone in the last hour (mailCount in src/auth.js).
create table "login_mail_count" ("id" text not null primary key, "userId" text not null unique references "login_user" ("id") on delete cascade, "count" integer not null, "since" date not null);
