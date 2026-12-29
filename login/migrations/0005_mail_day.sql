-- How many emails went out in a day, to new accounts and to all others (mailDay in src/auth.js).
create table "login_mail_day" ("id" text not null primary key, "day" text not null unique, "count" integer not null);
