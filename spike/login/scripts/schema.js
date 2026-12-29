// Prints the SQL for the login's tables, to put in a migration of the reader:
//   npm run -s schema > migrations/0001_login.sql
// After an update of Better Auth, compare it with what the migrations have (a test does).
import { DatabaseSync } from "node:sqlite";
import { getMigrations } from "better-auth/db/migration";
import { settings } from "../src/auth.js";

const env = { BASE_URL: "https://reader.example", APP_NAME: "Reader", AUTH_SECRET: "only for making the tables, never used for anything", MAIL_FROM: "a@reader.example" };
const { compileMigrations } = await getMigrations(settings(env, new DatabaseSync(":memory:"), () => {}));
console.log(await compileMigrations());
