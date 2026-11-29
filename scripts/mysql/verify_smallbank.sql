-- Run after BenchBase --create=true --load=true.
-- This script discovers the actual table-name casing from information_schema.
USE benchbase;

SELECT TABLE_NAME, ENGINE
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
ORDER BY TABLE_NAME;

-- Count rows in the SmallBank tables without assuming upper/lower-case names.
SET @count_sql = (
    SELECT GROUP_CONCAT(
        CONCAT(
            'SELECT ', QUOTE(TABLE_NAME),
            ' AS table_name, COUNT(*) AS row_count FROM `',
            REPLACE(TABLE_NAME, '`', '``'), '`'
        )
        SEPARATOR ' UNION ALL '
    )
    FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE()
      AND LOWER(TABLE_NAME) IN ('accounts', 'checking', 'savings')
);
SET @count_sql = IFNULL(@count_sql, 'SELECT "SmallBank tables not found" AS validation_message');
PREPARE count_stmt FROM @count_sql;
EXECUTE count_stmt;
DEALLOCATE PREPARE count_stmt;

-- Referential-integrity probes. A missing table is reported instead of guessed.
SET @accounts_table = (
    SELECT TABLE_NAME FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = 'accounts'
    LIMIT 1
);
SET @checking_table = (
    SELECT TABLE_NAME FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = 'checking'
    LIMIT 1
);
SET @savings_table = (
    SELECT TABLE_NAME FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = 'savings'
    LIMIT 1
);

SET @orphan_sql = IF(
    @accounts_table IS NULL OR @checking_table IS NULL OR @savings_table IS NULL,
    'SELECT "Missing one or more SmallBank tables; inspect the table list above" AS validation_message',
    CONCAT(
        'SELECT ''checking_orphans'' AS check_name, COUNT(*) AS orphan_rows ',
        'FROM `', REPLACE(@checking_table, '`', '``'), '` c ',
        'LEFT JOIN `', REPLACE(@accounts_table, '`', '``'), '` a ON a.custid=c.custid ',
        'WHERE a.custid IS NULL ',
        'UNION ALL ',
        'SELECT ''savings_orphans'' AS check_name, COUNT(*) AS orphan_rows ',
        'FROM `', REPLACE(@savings_table, '`', '``'), '` s ',
        'LEFT JOIN `', REPLACE(@accounts_table, '`', '``'), '` a ON a.custid=s.custid ',
        'WHERE a.custid IS NULL'
    )
);
PREPARE orphan_stmt FROM @orphan_sql;
EXECUTE orphan_stmt;
DEALLOCATE PREPARE orphan_stmt;

-- Expected: all three tables use InnoDB and both orphan_rows values are 0.
