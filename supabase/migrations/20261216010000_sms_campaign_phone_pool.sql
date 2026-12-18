-- Empty pool preserves the existing all-eligible-phones behavior.
ALTER TABLE sms_campaigns ADD COLUMN phone_pool_json json NOT NULL DEFAULT '[]'::json,
    ADD COLUMN rotation_device_id varchar(256);
