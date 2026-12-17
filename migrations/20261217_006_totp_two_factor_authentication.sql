-- TOTP multi-factor authentication. Safe to apply more than once.
ALTER TABLE public.users
    ADD COLUMN IF NOT EXISTS totp_secret_encrypted TEXT,
    ADD COLUMN IF NOT EXISTS totp_pending_secret_encrypted TEXT,
    ADD COLUMN IF NOT EXISTS totp_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS totp_enabled_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS totp_failed_attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS totp_locked_until TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS public.user_totp_recovery_codes (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    code_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    used_at TIMESTAMPTZ,
    CONSTRAINT user_totp_recovery_codes_user_hash_unique UNIQUE (user_id, code_hash)
);

CREATE INDEX IF NOT EXISTS idx_user_totp_recovery_codes_unused
    ON public.user_totp_recovery_codes (user_id)
    WHERE used_at IS NULL;

-- Persistent throttling for both tenant users and environment administrators.
-- The key is a SHA-256 digest; raw usernames/emails are never stored here.
CREATE TABLE IF NOT EXISTS public.mfa_login_attempts (
    subject_key CHAR(64) PRIMARY KEY,
    failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    locked_until TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mfa_login_attempts_locked_until
    ON public.mfa_login_attempts (locked_until)
    WHERE locked_until IS NOT NULL;

-- Atomic TOTP replay protection shared by tenant and platform-admin identities.
CREATE TABLE IF NOT EXISTS public.mfa_totp_replay_guard (
    subject_key CHAR(64) PRIMARY KEY,
    last_counter BIGINT NOT NULL CHECK (last_counter >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
