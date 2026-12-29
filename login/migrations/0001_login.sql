-- Better Auth's tables, made by scripts/schema.js. They share the reader's database, not its migrations.
create table "login_user" ("id" text not null primary key, "name" text not null, "email" text not null unique, "emailVerified" integer not null, "image" text, "createdAt" date not null, "updatedAt" date not null, "username" text unique, "displayUsername" text);

create table "login_session" ("id" text not null primary key, "expiresAt" date not null, "token" text not null unique, "createdAt" date not null, "updatedAt" date not null, "ipAddress" text, "userAgent" text, "userId" text not null references "login_user" ("id") on delete cascade);

create table "login_account" ("id" text not null primary key, "accountId" text not null, "providerId" text not null, "userId" text not null references "login_user" ("id") on delete cascade, "accessToken" text, "refreshToken" text, "idToken" text, "accessTokenExpiresAt" date, "refreshTokenExpiresAt" date, "scope" text, "password" text, "createdAt" date not null, "updatedAt" date not null);

create table "login_verification" ("id" text not null primary key, "identifier" text not null, "value" text not null, "expiresAt" date not null, "createdAt" date not null, "updatedAt" date not null);

create table "login_jwks" ("id" text not null primary key, "publicKey" text not null, "privateKey" text not null, "createdAt" date not null, "expiresAt" date, "alg" text, "crv" text);

create table "login_oauth_client" ("id" text not null primary key, "clientId" text not null unique, "clientSecret" text, "clientDiscoveryId" text, "disabled" integer, "skipConsent" integer, "enableEndSession" integer, "subjectType" text, "scopes" text, "clientCredentialsScopes" text, "userId" text references "login_user" ("id") on delete cascade, "createdAt" date, "updatedAt" date, "name" text, "uri" text, "icon" text, "contacts" text, "tos" text, "policy" text, "softwareId" text, "softwareVersion" text, "softwareStatement" text, "redirectUris" text not null, "postLogoutRedirectUris" text, "backchannelLogoutUri" text, "backchannelLogoutSessionRequired" integer, "tokenEndpointAuthMethod" text, "applicationType" text, "jwks" text, "jwksUri" text, "grantTypes" text, "responseTypes" text, "requirePKCE" integer, "dpopBoundAccessTokens" integer, "referenceId" text, "metadata" text);

create table "login_oauth_resource" ("id" text not null primary key, "identifier" text not null unique, "name" text not null, "accessTokenTtl" integer, "refreshTokenTtl" integer, "signingAlgorithm" text, "signingKeyId" text, "allowedScopes" text, "customClaims" text, "dpopBoundAccessTokensRequired" integer, "disabled" integer, "createdAt" date, "updatedAt" date, "policyVersion" integer, "metadata" text);

create table "login_oauth_client_resource" ("id" text not null primary key, "clientId" text not null references "login_oauth_client" ("clientId") on delete cascade, "resourceId" text not null references "login_oauth_resource" ("identifier") on delete cascade, "metadata" text, "createdAt" date);

create table "login_oauth_refresh_token" ("id" text not null primary key, "token" text not null unique, "clientId" text not null references "login_oauth_client" ("clientId") on delete cascade, "sessionId" text references "login_session" ("id") on delete set null, "userId" text not null references "login_user" ("id") on delete cascade, "referenceId" text, "authorizationCodeId" text, "resources" text, "requestedUserInfoClaims" text, "expiresAt" date not null, "createdAt" date not null, "revoked" date, "rotatedAt" date, "rotationReplayResponse" text, "rotationReplayExpiresAt" date, "authTime" date, "confirmation" text, "scopes" text not null);

create table "login_oauth_access_token" ("id" text not null primary key, "token" text not null unique, "clientId" text not null references "login_oauth_client" ("clientId") on delete cascade, "sessionId" text references "login_session" ("id") on delete set null, "userId" text references "login_user" ("id") on delete cascade, "referenceId" text, "authorizationCodeId" text, "resources" text, "requestedUserInfoClaims" text, "refreshId" text references "login_oauth_refresh_token" ("id") on delete cascade, "expiresAt" date not null, "createdAt" date not null, "revoked" date, "confirmation" text, "scopes" text not null);

create table "login_oauth_consent" ("id" text not null primary key, "clientId" text not null references "login_oauth_client" ("clientId") on delete cascade, "userId" text references "login_user" ("id") on delete cascade, "referenceId" text, "resources" text, "requestedUserInfoClaims" text, "scopes" text not null, "createdAt" date not null, "updatedAt" date not null);

create table "login_oauth_client_assertion" ("id" text not null primary key, "expiresAt" date not null);

create table "login_rate_limit" ("id" text not null primary key, "key" text not null unique, "count" integer not null, "lastRequest" bigint not null);

create index "login_session_userId_idx" on "login_session" ("userId");

create index "login_account_userId_idx" on "login_account" ("userId");

create index "login_verification_identifier_idx" on "login_verification" ("identifier");

create index "login_oauth_client_userId_idx" on "login_oauth_client" ("userId");

create index "login_oauth_client_resource_clientId_idx" on "login_oauth_client_resource" ("clientId");

create index "login_oauth_client_resource_resourceId_idx" on "login_oauth_client_resource" ("resourceId");

create index "login_oauth_refresh_token_clientId_idx" on "login_oauth_refresh_token" ("clientId");

create index "login_oauth_refresh_token_sessionId_idx" on "login_oauth_refresh_token" ("sessionId");

create index "login_oauth_refresh_token_userId_idx" on "login_oauth_refresh_token" ("userId");

create index "login_oauth_refresh_token_authorizationCodeId_idx" on "login_oauth_refresh_token" ("authorizationCodeId");

create index "login_oauth_access_token_clientId_idx" on "login_oauth_access_token" ("clientId");

create index "login_oauth_access_token_sessionId_idx" on "login_oauth_access_token" ("sessionId");

create index "login_oauth_access_token_userId_idx" on "login_oauth_access_token" ("userId");

create index "login_oauth_access_token_authorizationCodeId_idx" on "login_oauth_access_token" ("authorizationCodeId");

create index "login_oauth_access_token_refreshId_idx" on "login_oauth_access_token" ("refreshId");

create index "login_oauth_consent_clientId_idx" on "login_oauth_consent" ("clientId");

create index "login_oauth_consent_userId_idx" on "login_oauth_consent" ("userId");

create unique index "login_oauth_client_resource_clientId_resourceId_uidx" on "login_oauth_client_resource" ("clientId", "resourceId");
