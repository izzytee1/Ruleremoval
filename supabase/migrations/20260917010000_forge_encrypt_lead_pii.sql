-- Security review flagged SSN, EIN, DOB, and bank account number stored in
-- plain text on leads — anyone with direct database read access (a leaked
-- connection string, a compromised service key, a misconfigured backup) got
-- every lead's SSN and bank account with no extra step. The app now
-- encrypts these at the API boundary (core/crypto.py encrypt_lead_pii /
-- decrypt_lead_pii, services/lead_identity.py, api/router.py's lead_state).
-- Widening these columns first: Fernet ciphertext runs well over 100
-- characters even for a short plaintext like an SSN, so the old
-- varchar(40)/varchar(80) limits would truncate or reject it.
-- No existing rows to re-encrypt — this project's leads table is empty.
ALTER TABLE public.leads
  ALTER COLUMN date_of_birth TYPE TEXT,
  ALTER COLUMN ein TYPE TEXT,
  ALTER COLUMN ssn TYPE TEXT,
  ALTER COLUMN bank_account TYPE TEXT;
