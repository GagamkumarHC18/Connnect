-- Run this script in MySQL Workbench as an administrator.
-- Change the example password before executing. Never commit real credentials.
CREATE DATABASE IF NOT EXISTS connect_db
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'connect_user'@'localhost' IDENTIFIED BY 'CHANGE_ME';
CREATE USER IF NOT EXISTS 'connect_user'@'127.0.0.1' IDENTIFIED BY 'CHANGE_ME';

GRANT ALL PRIVILEGES ON connect_db.* TO 'connect_user'@'localhost';
GRANT ALL PRIVILEGES ON connect_db.* TO 'connect_user'@'127.0.0.1';
FLUSH PRIVILEGES;

USE connect_db;

-- The Flask init-db command creates the initial users table from models.py.
-- Add future module tables through versioned migrations, not manual edits.
