-- A closure tombstone serializes with issuance using the existing order primary key.
ALTER TABLE ticket_receipt ADD COLUMN state CHAR(1) NOT NULL DEFAULT 'S';
