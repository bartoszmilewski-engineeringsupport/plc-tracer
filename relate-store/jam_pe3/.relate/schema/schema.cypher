CREATE FULLTEXT INDEX `note_text` FOR (n:`Note`) ON EACH [n.`title`, n.`text`] OPTIONS {indexConfig: {`fulltext.analyzer`: 'standard-no-stop-words',`fulltext.eventually_consistent`: false}};
CREATE CONSTRAINT `alarm_code` FOR (n:`Alarm`) REQUIRE (n.`code`) IS UNIQUE;
CREATE CONSTRAINT `device_name` FOR (n:`Device`) REQUIRE (n.`name`) IS UNIQUE;
CREATE CONSTRAINT `stmt_id` FOR (n:`Stmt`) REQUIRE (n.`id`) IS UNIQUE;
CREATE CONSTRAINT `tag_path` FOR (n:`Tag`) REQUIRE (n.`path`) IS UNIQUE;
CREATE CONSTRAINT `zone_name` FOR (n:`Zone`) REQUIRE (n.`name`) IS UNIQUE;
