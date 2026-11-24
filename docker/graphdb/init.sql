-- 처음 컨테이너를 만들 때 한 번 실행됩니다.
CREATE EXTENSION IF NOT EXISTS age;
CREATE EXTENSION IF NOT EXISTS vector;
-- 모든 세션이 AGE를 바로 쓰도록
ALTER DATABASE erbot SET session_preload_libraries = 'age';
ALTER DATABASE erbot SET search_path = ag_catalog, "$user", public;
