-- =====================================================================================================
--  AODA Shield – database schema
--  Target : MySQL 8.0+ (also runs on MariaDB 10.6+)
--  Charset: utf8mb4 / utf8mb4_unicode_ci, engine InnoDB, all DATETIME values are stored in UTC.
--
--  Covers the whole system (ORM models: backend/db/models.py - keep both in sync):
--    * Users, roles, passwords, sessions, e-mail verification / password-reset / invite tokens
--    * Websites, scans (main URL + subdomains + scanning level), crawled pages
--    * The 7 engine runs per scan, consolidated issue types, element instances and raw engine findings
--    * Report files, report downloads, e-mails sent, rate limiting, CAPTCHA results
--    * Super-admin: system settings, audit log, dashboard views
--
--  Run:   mysql -u root -p < backend/database/aoda_shield.sql
--  The script creates the database `aodaShield` and is safe to re-run on an EMPTY database only
--  (it drops and recreates every table – never run it against a database with live data).
-- =====================================================================================================

CREATE DATABASE IF NOT EXISTS aodaShield
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;
USE aodaShield;

SET NAMES utf8mb4;
SET time_zone = '+00:00';
SET FOREIGN_KEY_CHECKS = 0;

DROP VIEW  IF EXISTS v_admin_kpis;
DROP VIEW  IF EXISTS v_daily_scan_stats;
DROP VIEW  IF EXISTS v_engine_health;
DROP VIEW  IF EXISTS v_user_scan_summary;
DROP TABLE IF EXISTS audit_logs;
DROP TABLE IF EXISTS system_settings;
DROP TABLE IF EXISTS rate_limit_hits;
DROP TABLE IF EXISTS captcha_verifications;
DROP TABLE IF EXISTS email_logs;
DROP TABLE IF EXISTS report_downloads;
DROP TABLE IF EXISTS report_files;
DROP TABLE IF EXISTS engine_findings;
DROP TABLE IF EXISTS issue_instances;
DROP TABLE IF EXISTS issue_type_wcag;
DROP TABLE IF EXISTS issue_types;
DROP TABLE IF EXISTS scan_engine_runs;
DROP TABLE IF EXISTS scan_pages;
DROP TABLE IF EXISTS scan_subdomains;
DROP TABLE IF EXISTS scan_contacts;
DROP TABLE IF EXISTS scans;
DROP TABLE IF EXISTS websites;
DROP TABLE IF EXISTS wcag_criteria;
DROP TABLE IF EXISTS engines;
DROP TABLE IF EXISTS login_attempts;
DROP TABLE IF EXISTS auth_tokens;
DROP TABLE IF EXISTS user_sessions;
DROP TABLE IF EXISTS users;

SET FOREIGN_KEY_CHECKS = 1;


-- =====================================================================================================
--  1. USERS & AUTHENTICATION
-- =====================================================================================================

-- Everyone who signs in: super admins and normal users.
-- A user row is also created (status = 'pending') when someone requests a report from the scan form,
-- so their scans are linked to them before they ever set a password.
CREATE TABLE users (
  id                   BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT,
  public_id            CHAR(36)         NOT NULL COMMENT 'UUID used in URLs/API instead of the numeric id',
  full_name            VARCHAR(120)     NOT NULL,
  email                VARCHAR(254)     NOT NULL COMMENT 'stored lower-case',
  phone                VARCHAR(32)      NULL,
  password_hash        VARCHAR(255)     NULL COMMENT 'scrypt hash (backend/services/passwords.py); NULL until a password is set',
  role                 ENUM('super_admin','user') NOT NULL DEFAULT 'user',
  status               ENUM('pending','active','inactive') NOT NULL DEFAULT 'pending'
                         COMMENT 'pending = e-mail not verified / no password yet, inactive = blocked by an admin',
  email_verified_at    DATETIME         NULL,
  last_login_at        DATETIME         NULL,
  last_login_ip        VARCHAR(45)      NULL COMMENT 'IPv4 or IPv6',
  failed_login_count   SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  locked_until         DATETIME         NULL COMMENT 'temporary lock after too many failed sign-ins',
  password_changed_at  DATETIME         NULL,
  created_by           BIGINT UNSIGNED  NULL COMMENT 'admin who created the account (NULL = self sign-up / scan form)',
  created_at           DATETIME         NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at           DATETIME         NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  deleted_at           DATETIME         NULL COMMENT 'soft delete: scans and reports of the user are kept',
  PRIMARY KEY (id),
  UNIQUE KEY uq_users_public_id (public_id),
  UNIQUE KEY uq_users_email (email),
  KEY ix_users_role_status (role, status),
  KEY ix_users_created_at (created_at),
  CONSTRAINT fk_users_created_by FOREIGN KEY (created_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Super admins and users';

-- Signed-in sessions (the HttpOnly cookie holds a random token; only its SHA-256 hash is stored).
CREATE TABLE user_sessions (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id         BIGINT UNSIGNED NOT NULL,
  token_hash      CHAR(64)        NOT NULL COMMENT 'SHA-256 hex of the session token',
  ip_address      VARCHAR(45)     NULL,
  user_agent      VARCHAR(512)    NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen_at    DATETIME        NULL,
  expires_at      DATETIME        NOT NULL,
  revoked_at      DATETIME        NULL COMMENT 'sign out, password change or admin deactivation',
  PRIMARY KEY (id),
  UNIQUE KEY uq_sessions_token (token_hash),
  KEY ix_sessions_user (user_id, expires_at),
  CONSTRAINT fk_sessions_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='Active and past sign-in sessions';

-- One-time tokens sent by e-mail: verify address, magic sign-in link, password reset, admin invite.
CREATE TABLE auth_tokens (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id         BIGINT UNSIGNED NULL,
  email           VARCHAR(254)    NOT NULL,
  purpose         ENUM('verify_email','sign_in_link','password_reset','invite') NOT NULL,
  token_hash      CHAR(64)        NOT NULL COMMENT 'SHA-256 hex – the raw token is only in the e-mail',
  scan_id         BIGINT UNSIGNED NULL COMMENT 'report that was unlocked with this verification link',
  ip_address      VARCHAR(45)     NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at      DATETIME        NOT NULL,
  used_at         DATETIME        NULL COMMENT 'set on first use – tokens work only once',
  PRIMARY KEY (id),
  UNIQUE KEY uq_auth_tokens_hash (token_hash),
  KEY ix_auth_tokens_email (email, purpose),
  KEY ix_auth_tokens_expires (expires_at),
  CONSTRAINT fk_auth_tokens_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='E-mail verification, sign-in, password-reset and invite tokens';

-- Every sign-in attempt (success or failure) – security review and the "users signed in" KPI.
CREATE TABLE login_attempts (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id         BIGINT UNSIGNED NULL,
  email           VARCHAR(254)    NOT NULL,
  success         TINYINT(1)      NOT NULL,
  failure_reason  ENUM('wrong_password','unknown_email','inactive','locked','not_verified') NULL,
  ip_address      VARCHAR(45)     NULL,
  user_agent      VARCHAR(512)    NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_login_user (user_id, created_at),
  KEY ix_login_email (email, created_at),
  KEY ix_login_created (created_at, success),
  CONSTRAINT fk_login_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Sign-in history';


-- =====================================================================================================
--  2. REFERENCE DATA
-- =====================================================================================================

-- The seven scan engines. `code` is internal only; the UI, reports and e-mails show `display_name`.
CREATE TABLE engines (
  id              TINYINT UNSIGNED NOT NULL AUTO_INCREMENT,
  code            VARCHAR(40)     NOT NULL COMMENT 'internal engine key used by the backend',
  display_name    VARCHAR(40)     NOT NULL COMMENT 'brand name shown to users',
  description     VARCHAR(255)    NULL,
  is_enabled      TINYINT(1)      NOT NULL DEFAULT 1,
  sort_order      TINYINT UNSIGNED NOT NULL DEFAULT 0,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_engines_code (code),
  UNIQUE KEY uq_engines_display (display_name)
) ENGINE=InnoDB COMMENT='Scan engines (Sentinel, Bastion, …)';

-- WCAG 2.0 – 2.2 success criteria (seeded below from backend/services/wcag_reference.py).
CREATE TABLE wcag_criteria (
  criterion       VARCHAR(8)      NOT NULL COMMENT 'e.g. 1.4.3',
  title           VARCHAR(160)    NOT NULL,
  level           ENUM('A','AA','AAA') NOT NULL,
  introduced_in   ENUM('2.0','2.1','2.2') NOT NULL,
  aoda_required   TINYINT(1)      NOT NULL DEFAULT 1 COMMENT 'AODA requires A + AA except 1.2.4 and 1.2.5',
  PRIMARY KEY (criterion),
  KEY ix_wcag_level (level)
) ENGINE=InnoDB COMMENT='WCAG success criteria';


-- =====================================================================================================
--  3. WEBSITES & SCANS
-- =====================================================================================================

-- One row per main website (replaces output/<site>/file_history.json).
CREATE TABLE websites (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  site_key        VARCHAR(255)    NOT NULL COMMENT 'folder-safe key, e.g. www_example_com',
  url             VARCHAR(2048)   NOT NULL COMMENT 'URL as first entered',
  normalized_url  VARCHAR(2048)   NOT NULL,
  host            VARCHAR(253)    NOT NULL COMMENT 'e.g. www.example.com',
  base_domain     VARCHAR(253)    NOT NULL COMMENT 'e.g. example.com – subdomains must end with it',
  name            VARCHAR(255)    NULL,
  output_folder   VARCHAR(512)    NULL COMMENT 'folder that holds the report files of this site',
  last_scan_id    BIGINT UNSIGNED NULL,
  last_scanned_at DATETIME        NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_websites_site_key (site_key),
  KEY ix_websites_host (host),
  KEY ix_websites_base_domain (base_domain)
) ENGINE=InnoDB COMMENT='Scanned websites';

-- One scan request (Step 1 website details + Step 2 CAPTCHA + Step 3 scan & report).
CREATE TABLE scans (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_uid           VARCHAR(40)     NOT NULL COMMENT 'public scan id, e.g. 20261124121208-32f19230',
  website_id         BIGINT UNSIGNED NOT NULL,
  user_id            BIGINT UNSIGNED NULL COMMENT 'owner once the e-mail is known / verified',
  -- contact details entered on the form (kept even if the user account is deleted)
  requester_name     VARCHAR(120)    NULL,
  requester_email    VARCHAR(254)    NULL,
  requester_phone    VARCHAR(32)     NULL,
  -- scan options
  scan_level         ENUM('A','AA','AAA') NOT NULL DEFAULT 'AA',
  force_rescan       TINYINT(1)      NOT NULL DEFAULT 0,
  reused_from_id     BIGINT UNSIGNED NULL COMMENT 'set when an existing report was re-sent instead of rescanning',
  waiting_for_id     BIGINT UNSIGNED NULL COMMENT 'scan of the same site that was already running when this was requested',
  max_pages_per_site SMALLINT UNSIGNED NOT NULL DEFAULT 20,
  max_crawl_depth    TINYINT UNSIGNED NOT NULL DEFAULT 1,
  -- progress
  status             ENUM('queued','running','completed','failed','cancelled') NOT NULL DEFAULT 'queued',
  current_stage      VARCHAR(80)     NULL COMMENT 'e.g. Crawling pages, Running engines, Generating report',
  progress           TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '0–100',
  -- results summary
  pages_scanned      SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  issues_total       INT UNSIGNED    NOT NULL DEFAULT 0,
  issues_critical    INT UNSIGNED    NOT NULL DEFAULT 0,
  issues_serious     INT UNSIGNED    NOT NULL DEFAULT 0,
  issues_moderate    INT UNSIGNED    NOT NULL DEFAULT 0,
  issues_minor       INT UNSIGNED    NOT NULL DEFAULT 0,
  needs_review       INT UNSIGNED    NOT NULL DEFAULT 0,
  issue_types        INT UNSIGNED    NOT NULL DEFAULT 0,
  wcag_criteria      SMALLINT UNSIGNED NOT NULL DEFAULT 0 COMMENT 'number of distinct criteria affected',
  engines_completed  TINYINT UNSIGNED NOT NULL DEFAULT 0,
  engines_total      TINYINT UNSIGNED NOT NULL DEFAULT 7,
  ai_status          ENUM('off','completed','unavailable') NOT NULL DEFAULT 'off' COMMENT 'unavailable = deterministic report',
  -- files & delivery
  scan_folder        VARCHAR(512)    NULL COMMENT 'e.g. scan_002 inside the website output folder',
  report_unlocked_at DATETIME        NULL COMMENT 'contact details submitted / e-mail verified',
  email_status       ENUM('not_requested','pending','sent','failed','not_configured') NOT NULL DEFAULT 'not_requested',
  email_error        VARCHAR(1000)   NULL,
  error_message      VARCHAR(2000)   NULL,
  -- request metadata
  client_ip          VARCHAR(45)     NULL,
  user_agent         VARCHAR(512)    NULL,
  captcha_passed     TINYINT(1)      NOT NULL DEFAULT 0,
  cancelled_by       BIGINT UNSIGNED NULL,
  -- timestamps
  queued_at          DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  started_at         DATETIME        NULL,
  completed_at       DATETIME        NULL,
  created_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  deleted_at         DATETIME        NULL COMMENT 'soft delete by a super admin',
  PRIMARY KEY (id),
  UNIQUE KEY uq_scans_uid (scan_uid),
  KEY ix_scans_website (website_id, created_at),
  KEY ix_scans_user (user_id, created_at),
  KEY ix_scans_email (requester_email, created_at),
  KEY ix_scans_status (status, created_at),
  KEY ix_scans_created (created_at),
  CONSTRAINT chk_scans_progress CHECK (progress <= 100),
  CONSTRAINT fk_scans_website   FOREIGN KEY (website_id)     REFERENCES websites (id) ON DELETE CASCADE,
  CONSTRAINT fk_scans_user      FOREIGN KEY (user_id)        REFERENCES users (id)    ON DELETE SET NULL,
  CONSTRAINT fk_scans_reused    FOREIGN KEY (reused_from_id) REFERENCES scans (id)    ON DELETE SET NULL,
  CONSTRAINT fk_scans_waiting   FOREIGN KEY (waiting_for_id) REFERENCES scans (id)    ON DELETE SET NULL,
  CONSTRAINT fk_scans_cancelled FOREIGN KEY (cancelled_by)   REFERENCES users (id)    ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Scan requests and their summary results';

ALTER TABLE websites
  ADD CONSTRAINT fk_websites_last_scan FOREIGN KEY (last_scan_id) REFERENCES scans (id) ON DELETE SET NULL;
ALTER TABLE auth_tokens
  ADD CONSTRAINT fk_auth_tokens_scan FOREIGN KEY (scan_id) REFERENCES scans (id) ON DELETE SET NULL;

-- People who asked for the detailed report of a scan (unlock form). Verified contacts can open the
-- report in their dashboard; several people may unlock the same report.
CREATE TABLE scan_contacts (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id         BIGINT UNSIGNED NOT NULL,
  user_id         BIGINT UNSIGNED NULL,
  email           VARCHAR(254)    NOT NULL,
  full_name       VARCHAR(120)    NULL,
  phone           VARCHAR(32)     NULL,
  requested_at    DATETIME        NULL,
  verified_at     DATETIME        NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_scan_contact (scan_id, email),
  KEY ix_contacts_email (email, verified_at),
  CONSTRAINT fk_contacts_scan FOREIGN KEY (scan_id) REFERENCES scans (id) ON DELETE CASCADE,
  CONSTRAINT fk_contacts_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Report access requests per scan';

-- Subdomains entered in Step 1 (validated: must belong to the main domain, max 5 by default).
CREATE TABLE scan_subdomains (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id         BIGINT UNSIGNED NOT NULL,
  host            VARCHAR(253)    NOT NULL COMMENT 'e.g. blog.example.com',
  url             VARCHAR(2048)   NOT NULL,
  pages_scanned   SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  status          ENUM('pending','scanned','failed') NOT NULL DEFAULT 'pending',
  error_message   VARCHAR(1000)   NULL,
  sort_order      TINYINT UNSIGNED NOT NULL DEFAULT 0,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_scan_subdomain (scan_id, host),
  CONSTRAINT fk_subdomains_scan FOREIGN KEY (scan_id) REFERENCES scans (id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='Subdomains included in a scan';

-- Pages found by the crawler (main site and subdomains).
CREATE TABLE scan_pages (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id         BIGINT UNSIGNED NOT NULL,
  subdomain_id    BIGINT UNSIGNED NULL COMMENT 'NULL = page of the main website',
  url             VARCHAR(2048)   NOT NULL,
  url_hash        CHAR(64)        NOT NULL COMMENT 'SHA-256 of url, for the unique key',
  page_title      VARCHAR(512)    NULL,
  crawl_depth     TINYINT UNSIGNED NOT NULL DEFAULT 0,
  http_status     SMALLINT UNSIGNED NULL,
  status          ENUM('scanned','failed','skipped') NOT NULL DEFAULT 'scanned',
  error_message   VARCHAR(1000)   NULL,
  issues_total    INT UNSIGNED    NOT NULL DEFAULT 0,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_scan_page (scan_id, url_hash),
  CONSTRAINT fk_pages_scan      FOREIGN KEY (scan_id)      REFERENCES scans (id)           ON DELETE CASCADE,
  CONSTRAINT fk_pages_subdomain FOREIGN KEY (subdomain_id) REFERENCES scan_subdomains (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Crawled pages per scan';

-- One row per engine per scan (status, timings, counts, report files).
CREATE TABLE scan_engine_runs (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id            BIGINT UNSIGNED NOT NULL,
  engine_id          TINYINT UNSIGNED NOT NULL,
  status             ENUM('pending','running','completed','failed','skipped') NOT NULL DEFAULT 'pending',
  engine_version     VARCHAR(40)     NULL,
  pages_scanned      SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  pages_failed       SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  issue_count        INT UNSIGNED    NOT NULL DEFAULT 0,
  needs_review_count INT UNSIGNED    NOT NULL DEFAULT 0,
  report_md_path     VARCHAR(512)    NULL COMMENT 'engine_reports/<brand>.md',
  raw_json_path      VARCHAR(512)    NULL COMMENT 'engine_reports/raw/<brand>.json',
  notes              JSON            NULL COMMENT 'engine notes and limitations',
  error_message      VARCHAR(2000)   NULL,
  started_at         DATETIME        NULL,
  finished_at        DATETIME        NULL,
  duration_ms        INT UNSIGNED    NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_scan_engine (scan_id, engine_id),
  KEY ix_engine_runs_engine (engine_id, status, finished_at),
  CONSTRAINT fk_engine_runs_scan   FOREIGN KEY (scan_id)   REFERENCES scans (id)   ON DELETE CASCADE,
  CONSTRAINT fk_engine_runs_engine FOREIGN KEY (engine_id) REFERENCES engines (id)
) ENGINE=InnoDB COMMENT='Engine runs per scan';


-- =====================================================================================================
--  4. FINDINGS (consolidated report data)
-- =====================================================================================================

-- Consolidated issue types of a scan (duplicates from different engines merged).
CREATE TABLE issue_types (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id            BIGINT UNSIGNED NOT NULL,
  type_key           VARCHAR(64)     NOT NULL COMMENT 'IssueType.id from the consolidation step',
  canonical_engine   TINYINT UNSIGNED NULL,
  canonical_rule     VARCHAR(160)    NULL,
  title              VARCHAR(500)    NOT NULL,
  description        TEXT            NULL,
  remediation        TEXT            NULL,
  severity           ENUM('critical','serious','moderate','minor') NOT NULL,
  wcag_level         ENUM('A','AA','AAA') NULL COMMENT 'highest-priority level among linked criteria',
  instance_count     INT UNSIGNED    NOT NULL DEFAULT 0,
  page_count         INT UNSIGNED    NOT NULL DEFAULT 0,
  engines_count      TINYINT UNSIGNED NOT NULL DEFAULT 1 COMMENT 'detected by N engines',
  needs_review       TINYINT(1)      NOT NULL DEFAULT 0,
  merged_from        JSON            NULL COMMENT 'engine:rule keys merged into this type',
  ai_title           VARCHAR(500)    NULL,
  ai_description     TEXT            NULL,
  ai_remediation     JSON            NULL,
  sort_order         INT UNSIGNED    NOT NULL DEFAULT 0,
  created_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_issue_type (scan_id, type_key),
  KEY ix_issue_types_severity (scan_id, severity),
  CONSTRAINT fk_issue_types_scan   FOREIGN KEY (scan_id)          REFERENCES scans (id)   ON DELETE CASCADE,
  CONSTRAINT fk_issue_types_engine FOREIGN KEY (canonical_engine) REFERENCES engines (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Consolidated issue types per scan';

-- WCAG criteria linked to an issue type (many-to-many).
CREATE TABLE issue_type_wcag (
  issue_type_id   BIGINT UNSIGNED NOT NULL,
  criterion       VARCHAR(8)      NOT NULL,
  PRIMARY KEY (issue_type_id, criterion),
  KEY ix_itw_criterion (criterion),
  CONSTRAINT fk_itw_issue_type FOREIGN KEY (issue_type_id) REFERENCES issue_types (id) ON DELETE CASCADE,
  CONSTRAINT fk_itw_criterion  FOREIGN KEY (criterion)     REFERENCES wcag_criteria (criterion)
) ENGINE=InnoDB COMMENT='Issue type ↔ WCAG criterion';

-- One affected element on one page (ElementIssue) – an issue type has many instances.
CREATE TABLE issue_instances (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  issue_type_id   BIGINT UNSIGNED NOT NULL,
  scan_id         BIGINT UNSIGNED NOT NULL,
  page_id         BIGINT UNSIGNED NULL,
  page_url        VARCHAR(2048)   NOT NULL,
  element_key     VARCHAR(255)    NOT NULL COMMENT 'html fingerprint / location key',
  selector        TEXT            NULL,
  xpath           TEXT            NULL,
  html_snippet    TEXT            NULL,
  severity        ENUM('critical','serious','moderate','minor') NOT NULL,
  engines_count   TINYINT UNSIGNED NOT NULL DEFAULT 1,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_instances_type (issue_type_id),
  KEY ix_instances_scan_page (scan_id, page_id),
  CONSTRAINT fk_instances_type FOREIGN KEY (issue_type_id) REFERENCES issue_types (id) ON DELETE CASCADE,
  CONSTRAINT fk_instances_scan FOREIGN KEY (scan_id)       REFERENCES scans (id)       ON DELETE CASCADE,
  CONSTRAINT fk_instances_page FOREIGN KEY (page_id)       REFERENCES scan_pages (id)  ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Affected elements per issue type';

-- Raw finding exactly as one engine reported it (Finding). Linked to the merged instance.
CREATE TABLE engine_findings (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id            BIGINT UNSIGNED NOT NULL,
  engine_run_id      BIGINT UNSIGNED NOT NULL,
  instance_id        BIGINT UNSIGNED NULL,
  rule_id            VARCHAR(160)    NOT NULL,
  title              VARCHAR(500)    NULL,
  description        TEXT            NULL,
  severity           ENUM('critical','serious','moderate','minor') NOT NULL COMMENT 'normalised',
  original_severity  VARCHAR(40)     NULL COMMENT 'exactly as the engine reported it',
  severity_source    ENUM('engine','derived') NOT NULL DEFAULT 'engine',
  is_needs_review    TINYINT(1)      NOT NULL DEFAULT 0,
  wcag               JSON            NULL COMMENT 'list of criteria, e.g. ["1.4.3"]',
  page_url           VARCHAR(2048)   NOT NULL,
  selector           TEXT            NULL,
  xpath              TEXT            NULL,
  node_path          TEXT            NULL,
  html_snippet       TEXT            NULL,
  evidence           TEXT            NULL,
  remediation        TEXT            NULL,
  help_url           VARCHAR(1024)   NULL,
  tags               JSON            NULL,
  created_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_findings_scan (scan_id),
  KEY ix_findings_run_rule (engine_run_id, rule_id),
  KEY ix_findings_instance (instance_id),
  CONSTRAINT fk_findings_scan     FOREIGN KEY (scan_id)       REFERENCES scans (id)            ON DELETE CASCADE,
  CONSTRAINT fk_findings_run      FOREIGN KEY (engine_run_id) REFERENCES scan_engine_runs (id) ON DELETE CASCADE,
  CONSTRAINT fk_findings_instance FOREIGN KEY (instance_id)   REFERENCES issue_instances (id)  ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Raw engine findings';


-- =====================================================================================================
--  5. REPORTS, DOWNLOADS & E-MAIL
-- =====================================================================================================

-- Files generated for a scan (consolidated PDF / Markdown, engine reports, raw JSON, zip).
CREATE TABLE report_files (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  scan_id         BIGINT UNSIGNED NOT NULL,
  engine_run_id   BIGINT UNSIGNED NULL COMMENT 'NULL for consolidated files',
  file_type       ENUM('consolidated_pdf','consolidated_md','engine_md','engine_raw_json','zip') NOT NULL,
  file_name       VARCHAR(255)    NOT NULL,
  file_path       VARCHAR(1024)   NOT NULL COMMENT 'relative to the output folder',
  mime_type       VARCHAR(100)    NOT NULL,
  size_bytes      BIGINT UNSIGNED NOT NULL DEFAULT 0,
  page_count      INT UNSIGNED    NULL COMMENT 'PDF pages',
  sha256          CHAR(64)        NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_report_files_scan (scan_id, file_type),
  CONSTRAINT fk_report_files_scan FOREIGN KEY (scan_id)       REFERENCES scans (id)            ON DELETE CASCADE,
  CONSTRAINT fk_report_files_run  FOREIGN KEY (engine_run_id) REFERENCES scan_engine_runs (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Generated report files';

-- Who downloaded which report file and when (dashboard downloads).
CREATE TABLE report_downloads (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  report_file_id  BIGINT UNSIGNED NOT NULL,
  user_id         BIGINT UNSIGNED NULL,
  ip_address      VARCHAR(45)     NULL,
  user_agent      VARCHAR(512)    NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_downloads_file (report_file_id, created_at),
  KEY ix_downloads_user (user_id, created_at),
  CONSTRAINT fk_downloads_file FOREIGN KEY (report_file_id) REFERENCES report_files (id) ON DELETE CASCADE,
  CONSTRAINT fk_downloads_user FOREIGN KEY (user_id)        REFERENCES users (id)        ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Report download log';

-- Every e-mail the system sends (report, verification, sign-in, password reset, invite).
CREATE TABLE email_logs (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  email_type      ENUM('report','verification','sign_in_link','password_reset','invite','notification') NOT NULL,
  scan_id         BIGINT UNSIGNED NULL,
  user_id         BIGINT UNSIGNED NULL,
  to_email        VARCHAR(254)    NOT NULL,
  cc_emails       JSON            NULL COMMENT 'list of CC addresses (EMAIL_CC)',
  subject         VARCHAR(255)    NOT NULL,
  provider        ENUM('smtp','sendgrid','none') NOT NULL DEFAULT 'smtp',
  provider_msg_id VARCHAR(255)    NULL,
  attachments     JSON            NULL COMMENT 'list of {name, size_bytes}',
  status          ENUM('queued','sent','failed') NOT NULL DEFAULT 'queued',
  error_message   VARCHAR(1000)   NULL,
  attempts        TINYINT UNSIGNED NOT NULL DEFAULT 0,
  sent_at         DATETIME        NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_email_scan (scan_id),
  KEY ix_email_user (user_id, created_at),
  KEY ix_email_status (status, created_at),
  KEY ix_email_type_created (email_type, created_at),
  CONSTRAINT fk_email_scan FOREIGN KEY (scan_id) REFERENCES scans (id) ON DELETE SET NULL,
  CONSTRAINT fk_email_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Sent e-mails';


-- =====================================================================================================
--  6. SECURITY: CAPTCHA & RATE LIMITS
-- =====================================================================================================

-- Result of each Google reCAPTCHA (or Turnstile) check in Step 2.
CREATE TABLE captcha_verifications (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  provider        ENUM('recaptcha','turnstile') NOT NULL DEFAULT 'recaptcha',
  success         TINYINT(1)      NOT NULL,
  hostname        VARCHAR(253)    NULL COMMENT 'hostname returned by the provider',
  error_codes     JSON            NULL,
  scan_id         BIGINT UNSIGNED NULL,
  ip_address      VARCHAR(45)     NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_captcha_created (created_at, success),
  CONSTRAINT fk_captcha_scan FOREIGN KEY (scan_id) REFERENCES scans (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='CAPTCHA verification results';

-- Sliding-window rate limiting (replaces data/rate_limits.json).
-- bucket_key examples: scan:ip:<sha256>, scan:email:<sha256>, scan:site:<sha256>, unlock:ip:<sha256>
CREATE TABLE rate_limit_hits (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  bucket_key      VARCHAR(100)    NOT NULL COMMENT 'action + hashed IP/e-mail/site – no plain personal data',
  created_at      DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  KEY ix_rate_bucket_time (bucket_key, created_at)
) ENGINE=InnoDB COMMENT='Rate-limit hits (delete rows older than 1 day with a scheduled job)';


-- =====================================================================================================
--  7. SUPER ADMIN: SETTINGS & AUDIT LOG
-- =====================================================================================================

-- Settings a super admin can change without editing .env (secrets stay in .env, never here).
CREATE TABLE system_settings (
  setting_key     VARCHAR(80)     NOT NULL,
  setting_value   JSON            NOT NULL,
  value_type      ENUM('int','bool','string','list') NOT NULL,
  description     VARCHAR(255)    NULL,
  updated_by      BIGINT UNSIGNED NULL,
  updated_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (setting_key),
  CONSTRAINT fk_settings_user FOREIGN KEY (updated_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Editable system settings';

-- What admins (and the system) did: user created/edited/deactivated, scan cancelled/deleted, settings changed…
CREATE TABLE audit_logs (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  actor_user_id   BIGINT UNSIGNED NULL COMMENT 'NULL = system',
  action          VARCHAR(60)     NOT NULL COMMENT 'e.g. user.create, user.deactivate, scan.cancel, scan.delete, settings.update, auth.password_change',
  entity_type     ENUM('user','scan','website','setting','engine','report','session') NOT NULL,
  entity_id       VARCHAR(64)     NULL,
  old_values      JSON            NULL,
  new_values      JSON            NULL,
  ip_address      VARCHAR(45)     NULL,
  user_agent      VARCHAR(512)    NULL,
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_audit_actor (actor_user_id, created_at),
  KEY ix_audit_entity (entity_type, entity_id),
  KEY ix_audit_created (created_at),
  CONSTRAINT fk_audit_actor FOREIGN KEY (actor_user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='Admin and security audit trail';


-- =====================================================================================================
--  8. VIEWS FOR THE SUPER-ADMIN DASHBOARD
-- =====================================================================================================

-- Scans per day (chart "Scans per day" and the status split).
CREATE VIEW v_daily_scan_stats AS
SELECT DATE(s.created_at)                                   AS scan_date,
       COUNT(*)                                             AS scans_total,
       SUM(s.status = 'completed')                          AS scans_completed,
       SUM(s.status = 'failed')                             AS scans_failed,
       SUM(s.status IN ('queued','running'))                AS scans_active,
       SUM(s.status = 'cancelled')                          AS scans_cancelled,
       SUM(s.issues_total)                                  AS issues_total,
       SUM(s.issues_critical)                               AS issues_critical,
       SUM(s.issues_serious)                                AS issues_serious,
       SUM(s.issues_moderate)                               AS issues_moderate,
       SUM(s.issues_minor)                                  AS issues_minor
FROM scans s
WHERE s.deleted_at IS NULL
GROUP BY DATE(s.created_at);

-- KPI tiles for the last 30 days (the backend can run the same query with another date range).
CREATE VIEW v_admin_kpis AS
SELECT
  (SELECT COUNT(*) FROM scans WHERE deleted_at IS NULL AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY)                          AS total_scans_30d,
  (SELECT COUNT(*) FROM scans WHERE deleted_at IS NULL AND status = 'completed' AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY) AS reports_generated_30d,
  (SELECT COUNT(*) FROM scans WHERE deleted_at IS NULL AND status = 'failed'    AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY) AS failed_scans_30d,
  (SELECT COUNT(*) FROM login_attempts WHERE success = 1 AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY)                         AS sign_ins_30d,
  (SELECT COUNT(DISTINCT user_id) FROM login_attempts WHERE success = 1 AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY)          AS users_signed_in_30d,
  (SELECT COUNT(*) FROM users WHERE deleted_at IS NULL)                                                                               AS registered_users,
  (SELECT COUNT(*) FROM users WHERE deleted_at IS NULL AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY)                           AS new_users_30d,
  (SELECT COUNT(*) FROM email_logs WHERE status = 'sent' AND created_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY)                         AS emails_sent_30d,
  (SELECT COUNT(*) FROM scans WHERE deleted_at IS NULL AND status IN ('queued','running'))                                            AS scans_active_now;

-- Engine health panel: success rate and average duration over the last 30 days.
CREATE VIEW v_engine_health AS
SELECT e.id                                                            AS engine_id,
       e.display_name,
       COUNT(r.id)                                                     AS runs,
       SUM(r.status = 'completed')                                     AS runs_completed,
       ROUND(100 * SUM(r.status = 'completed') / NULLIF(COUNT(r.id), 0), 1) AS success_rate_pct,
       ROUND(AVG(CASE WHEN r.status = 'completed' THEN r.duration_ms END) / 1000, 1) AS avg_duration_s
FROM engines e
LEFT JOIN scan_engine_runs r
       ON r.engine_id = e.id AND r.finished_at >= UTC_TIMESTAMP() - INTERVAL 30 DAY
GROUP BY e.id, e.display_name;

-- User management table: scans per user and last scan.
CREATE VIEW v_user_scan_summary AS
SELECT u.id                       AS user_id,
       u.public_id,
       u.full_name,
       u.email,
       u.phone,
       u.role,
       u.status,
       u.last_login_at,
       u.created_at,
       COUNT(s.id)                AS scans_total,
       MAX(s.created_at)          AS last_scan_at
FROM users u
LEFT JOIN scans s ON s.user_id = u.id AND s.deleted_at IS NULL
WHERE u.deleted_at IS NULL
GROUP BY u.id;


-- =====================================================================================================
--  9. SEED DATA
-- =====================================================================================================

INSERT INTO engines (code, display_name, description, sort_order) VALUES
  ('axe_core',               'Sentinel',   'Rule-based automated WCAG checks',                1),
  ('ibm_accessibility',      'Bastion',    'Enterprise accessibility rule set',               2),
  ('siteimprove_alfa',       'Polaris',    'ACT-rules based conformance checks',              3),
  ('pa11y',                  'Pathfinder', 'WCAG 2 AA page checks',                           4),
  ('sa11y',                  'Beacon',     'Content and readability checks',                  5),
  ('lighthouse',             'Atlas',      'Accessibility audit with an overall score',       6),
  ('accessibility_insights', 'Insight',    'Automated checks plus items for manual review',   7);

INSERT INTO system_settings (setting_key, setting_value, value_type, description) VALUES
  ('max_pages_per_site',        '20',    'int',    'Pages crawled per website or subdomain'),
  ('max_crawl_depth',           '1',     'int',    'Link depth followed from the start page'),
  ('max_subdomains',            '5',     'int',    'Subdomains allowed per scan (Step 1)'),
  ('default_scan_level',        '"AA"',  'string', 'Pre-selected scanning level: A, AA or AAA'),
  ('captcha_enabled',           'true',  'bool',   'Require Google reCAPTCHA in Step 2'),
  ('rate_scans_per_ip_hour',    '5',     'int',    'New scans per IP address per hour'),
  ('rate_scans_per_email_day',  '3',     'int',    'New scans per e-mail address per day'),
  ('rate_scans_per_site_hour',  '1',     'int',    'New scans per website per hour'),
  ('rate_scans_per_day_total',  '50',    'int',    'New scans per day for the whole system'),
  ('verification_link_hours',   '24',    'int',    'Validity of e-mail verification links'),
  ('session_days',              '7',     'int',    'Sign-in session length'),
  ('email_cc',                  '[]',    'list',   'Addresses copied on every report e-mail'),
  ('email_attach_engine_reports','false','bool',   'Attach the 7 engine reports (false = consolidated PDF only)');

-- First super admin with a temporary password for the first sign-in (see SERVER_DEPLOYMENT_GUIDE.md):
--   e-mail: admin@aodashield.com   password: Abacus@123   (scrypt hash below, backend/services/passwords.py)
-- CHANGE THIS PASSWORD right after the first sign-in (Super admin -> My profile -> Change password), or set a
-- new one on the server with:  venv/bin/python tools/create_admin.py admin@aodashield.com "Super Admin"
INSERT INTO users (public_id, full_name, email, password_hash, role, status, email_verified_at, password_changed_at)
VALUES (UUID(), 'Super Admin', 'admin@aodashield.com',
        'scrypt$16384$8$1$Z0hgHBLpfg/ABR89b7JSLw==$c/j/D3ggRnh8AG4Muk0ZQr8O1j0SLzWrBuKD6FmcabpyNYLYKMDqCsE3RrFBETIJC4MqZ/gni8LfPazYEIdOTQ==',
        'super_admin', 'active', UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- WCAG 2.2 success criteria (generated from backend/services/wcag_reference.py)
INSERT INTO wcag_criteria (criterion, title, level, introduced_in, aoda_required) VALUES
  ('1.1.1', 'Non-text Content', 'A', '2.0', 1),
  ('1.2.1', 'Audio-only and Video-only (Prerecorded)', 'A', '2.0', 1),
  ('1.2.2', 'Captions (Prerecorded)', 'A', '2.0', 1),
  ('1.2.3', 'Audio Description or Media Alternative (Prerecorded)', 'A', '2.0', 1),
  ('1.2.4', 'Captions (Live)', 'AA', '2.0', 0),
  ('1.2.5', 'Audio Description (Prerecorded)', 'AA', '2.0', 0),
  ('1.2.6', 'Sign Language (Prerecorded)', 'AAA', '2.0', 0),
  ('1.2.7', 'Extended Audio Description (Prerecorded)', 'AAA', '2.0', 0),
  ('1.2.8', 'Media Alternative (Prerecorded)', 'AAA', '2.0', 0),
  ('1.2.9', 'Audio-only (Live)', 'AAA', '2.0', 0),
  ('1.3.1', 'Info and Relationships', 'A', '2.0', 1),
  ('1.3.2', 'Meaningful Sequence', 'A', '2.0', 1),
  ('1.3.3', 'Sensory Characteristics', 'A', '2.0', 1),
  ('1.3.4', 'Orientation', 'AA', '2.1', 1),
  ('1.3.5', 'Identify Input Purpose', 'AA', '2.1', 1),
  ('1.3.6', 'Identify Purpose', 'AAA', '2.1', 0),
  ('1.4.1', 'Use of Color', 'A', '2.0', 1),
  ('1.4.2', 'Audio Control', 'A', '2.0', 1),
  ('1.4.3', 'Contrast (Minimum)', 'AA', '2.0', 1),
  ('1.4.4', 'Resize Text', 'AA', '2.0', 1),
  ('1.4.5', 'Images of Text', 'AA', '2.0', 1),
  ('1.4.6', 'Contrast (Enhanced)', 'AAA', '2.0', 0),
  ('1.4.7', 'Low or No Background Audio', 'AAA', '2.0', 0),
  ('1.4.8', 'Visual Presentation', 'AAA', '2.0', 0),
  ('1.4.9', 'Images of Text (No Exception)', 'AAA', '2.0', 0),
  ('1.4.10', 'Reflow', 'AA', '2.1', 1),
  ('1.4.11', 'Non-text Contrast', 'AA', '2.1', 1),
  ('1.4.12', 'Text Spacing', 'AA', '2.1', 1),
  ('1.4.13', 'Content on Hover or Focus', 'AA', '2.1', 1),
  ('2.1.1', 'Keyboard', 'A', '2.0', 1),
  ('2.1.2', 'No Keyboard Trap', 'A', '2.0', 1),
  ('2.1.3', 'Keyboard (No Exception)', 'AAA', '2.0', 0),
  ('2.1.4', 'Character Key Shortcuts', 'A', '2.1', 1),
  ('2.2.1', 'Timing Adjustable', 'A', '2.0', 1),
  ('2.2.2', 'Pause, Stop, Hide', 'A', '2.0', 1),
  ('2.2.3', 'No Timing', 'AAA', '2.0', 0),
  ('2.2.4', 'Interruptions', 'AAA', '2.0', 0),
  ('2.2.5', 'Re-authenticating', 'AAA', '2.0', 0),
  ('2.2.6', 'Timeouts', 'AAA', '2.1', 0),
  ('2.3.1', 'Three Flashes or Below Threshold', 'A', '2.0', 1),
  ('2.3.2', 'Three Flashes', 'AAA', '2.0', 0),
  ('2.3.3', 'Animation from Interactions', 'AAA', '2.1', 0),
  ('2.4.1', 'Bypass Blocks', 'A', '2.0', 1),
  ('2.4.2', 'Page Titled', 'A', '2.0', 1),
  ('2.4.3', 'Focus Order', 'A', '2.0', 1),
  ('2.4.4', 'Link Purpose (In Context)', 'A', '2.0', 1),
  ('2.4.5', 'Multiple Ways', 'AA', '2.0', 1),
  ('2.4.6', 'Headings and Labels', 'AA', '2.0', 1),
  ('2.4.7', 'Focus Visible', 'AA', '2.0', 1),
  ('2.4.8', 'Location', 'AAA', '2.0', 0),
  ('2.4.9', 'Link Purpose (Link Only)', 'AAA', '2.0', 0),
  ('2.4.10', 'Section Headings', 'AAA', '2.0', 0),
  ('2.4.11', 'Focus Not Obscured (Minimum)', 'AA', '2.2', 1),
  ('2.4.12', 'Focus Not Obscured (Enhanced)', 'AAA', '2.2', 0),
  ('2.4.13', 'Focus Appearance', 'AAA', '2.2', 0),
  ('2.5.1', 'Pointer Gestures', 'A', '2.1', 1),
  ('2.5.2', 'Pointer Cancellation', 'A', '2.1', 1),
  ('2.5.3', 'Label in Name', 'A', '2.1', 1),
  ('2.5.4', 'Motion Actuation', 'A', '2.1', 1),
  ('2.5.5', 'Target Size (Enhanced)', 'AAA', '2.1', 0),
  ('2.5.6', 'Concurrent Input Mechanisms', 'AAA', '2.1', 0),
  ('2.5.7', 'Dragging Movements', 'AA', '2.2', 1),
  ('2.5.8', 'Target Size (Minimum)', 'AA', '2.2', 1),
  ('3.1.1', 'Language of Page', 'A', '2.0', 1),
  ('3.1.2', 'Language of Parts', 'AA', '2.0', 1),
  ('3.1.3', 'Unusual Words', 'AAA', '2.0', 0),
  ('3.1.4', 'Abbreviations', 'AAA', '2.0', 0),
  ('3.1.5', 'Reading Level', 'AAA', '2.0', 0),
  ('3.1.6', 'Pronunciation', 'AAA', '2.0', 0),
  ('3.2.1', 'On Focus', 'A', '2.0', 1),
  ('3.2.2', 'On Input', 'A', '2.0', 1),
  ('3.2.3', 'Consistent Navigation', 'AA', '2.0', 1),
  ('3.2.4', 'Consistent Identification', 'AA', '2.0', 1),
  ('3.2.5', 'Change on Request', 'AAA', '2.0', 0),
  ('3.2.6', 'Consistent Help', 'A', '2.2', 1),
  ('3.3.1', 'Error Identification', 'A', '2.0', 1),
  ('3.3.2', 'Labels or Instructions', 'A', '2.0', 1),
  ('3.3.3', 'Error Suggestion', 'AA', '2.0', 1),
  ('3.3.4', 'Error Prevention (Legal, Financial, Data)', 'AA', '2.0', 1),
  ('3.3.5', 'Help', 'AAA', '2.0', 0),
  ('3.3.6', 'Error Prevention (All)', 'AAA', '2.0', 0),
  ('3.3.7', 'Redundant Entry', 'A', '2.2', 1),
  ('3.3.8', 'Accessible Authentication (Minimum)', 'AA', '2.2', 1),
  ('3.3.9', 'Accessible Authentication (Enhanced)', 'AAA', '2.2', 0),
  ('4.1.1', 'Parsing (obsolete and removed in WCAG 2.2)', 'A', '2.0', 1),
  ('4.1.2', 'Name, Role, Value', 'A', '2.0', 1),
  ('4.1.3', 'Status Messages', 'AA', '2.1', 1);

-- End of schema
