import sqlite3
import json
from contextlib import closing, contextmanager


def _ensure_quotes(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS air_info '
                 '(departcity TEXT, arrivalcity TEXT, date TEXT, price INT, platform TEXT, details TEXT)')
    if 'details' not in {row[1] for row in conn.execute('PRAGMA table_info(air_info)')}:
        conn.execute('ALTER TABLE air_info ADD COLUMN details TEXT')


def save_flight_quotes(db_path, depart, arrival, day, platform, quotes):
    """Replace one successful route/day snapshot; calendar quotes remain identifiable."""
    with closing(sqlite3.connect(db_path)) as conn, conn:
        _ensure_quotes(conn)
        conn.execute('DELETE FROM air_info WHERE departcity=? AND arrivalcity=? AND date=? '
                     'AND platform=? AND details IS NOT NULL', (depart, arrival, day, platform))
        conn.executemany('INSERT INTO air_info (departcity, arrivalcity, date, price, platform, details) VALUES (?, ?, ?, ?, ?, ?)', [
            (depart, arrival, day, quote['price'], platform, json.dumps(quote, ensure_ascii=False))
            for quote in quotes
        ])


def save_prices(db_path, rows):
    if not rows:
        return

    # Refresh the returned dates atomically, including in databases created by older versions.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        _ensure_quotes(conn)
        conn.executemany(
            'DELETE FROM air_info WHERE departcity = ? AND arrivalcity = ? AND date = ? AND platform = ? AND details IS NULL',
            ((depart, arrival, date, platform) for depart, arrival, date, _, platform in rows)
        )
        conn.executemany(
            'INSERT INTO air_info (departcity, arrivalcity, date, price, platform) VALUES (?, ?, ?, ?, ?)',
            rows
        )


@contextmanager
def _price_tables(db_paths, *, write=False):
    paths = [path for path in db_paths if path.is_file()]
    if not paths:
        yield None, []
        return

    with closing(sqlite3.connect(paths[0])) as conn, conn:
        schemas = ['main']
        for index, path in enumerate(paths[1:], start=1):
            schema = f'prices_{index}'
            conn.execute(f'ATTACH DATABASE ? AS {schema}', (str(path),))
            schemas.append(schema)

        conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        tables = [
            f'{schema}.air_info'
            for schema in schemas
            if conn.execute(
                f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = 'air_info'"
            ).fetchone()
        ]
        yield conn, tables


def price_date_range(db_paths):
    with _price_tables(db_paths) as (conn, tables):
        ranges = [
            conn.execute(f'SELECT MIN(date), MAX(date) FROM {table}').fetchone()
            for table in tables
        ]
    first = min((start for start, _ in ranges if start is not None), default=None)
    last = max((end for _, end in ranges if end is not None), default=None)
    return first, last


def cleanup_prices(db_paths, before=None, expected_count=None, *, start_date=None, end_date=None):
    condition, dates = ('date < ?', (before,)) if before is not None else (
        'date BETWEEN ? AND ?', (start_date, end_date)
    )
    deleting = expected_count is not None
    with _price_tables(db_paths, write=deleting) as (conn, tables):
        count = sum(
            conn.execute(f'SELECT COUNT(*) FROM {table} WHERE {condition}', dates).fetchone()[0]
            for table in tables
        )
        if not deleting or count != expected_count:
            return count, False

        for table in tables:
            conn.execute(f'DELETE FROM {table} WHERE {condition}', dates)
        return count, True

'''写一个类打包成库，通用于储存信息的sqlite'''
'''函数返回值可优化'''
'''使用：使用'''
'''说明：1、单例模式连接数据库：避免数据库connect过多导致数据库down
        2、根据数据库增删查改性能对比，统一使用execute进行常规数据库操作
        3、且不做try操作：1、影响性能 2、若报错，外部调用无法确定问题所在，'''

class LiteDb(object):
    _instance = None

    def __new__(cls, *args, **kw):
        if cls._instance is None:
            cls._instance = object.__new__(cls)
        return cls._instance

    def openDb(self, dbname):
        self.dbname = dbname
        self.conn = sqlite3.connect(self.dbname)
        self.cursor = self.conn.cursor()

    def closeDb(self):
        '''
        关闭数据库
        :return:
        '''
        self.cursor.close()
        self.conn.close()

    def createTables(self, sql):
        '''
        example：'create table userinfo(name text, email text)'
        :return: result=[1,None]
        '''
        self.cursor.execute(sql)
        self.conn.commit()
        result = [1, None]
        return result

    def dropTables(self, sql):
        '''
        example:'drop table userinfo'
        :param sql:
        :return:result=[1,None]
        '''
        self.cursor.execute(sql)
        self.conn.commit()
        result = [1, None]
        return result

    def executeSql(self, sql, value=None):
        '''
        执行单个sql语句，只需要传入sql语句和值便可
        :param sql:'insert into user(name,password,number,status) values(?,?,?,?)'
                    'delete from user where name=?'
                    'updata user set status=? where name=?'
                    'select * from user where id=%s'
        :param value:[(123456,123456,123456,123456),(123,123,123,123)]
                value:'123456'
                value:(123,123)
        :return:result=[1,None]
        '''

        '''增、删、查、改'''
        if isinstance(value,list) and isinstance(value[0],(list,tuple)):
            for valu in value:
                self.cursor.execute(sql, valu)
            else:
                self.conn.commit()
                result = [1, self.cursor.fetchall()]
        else:
            '''执行单条语句：字符串、整型、数组'''
            if value:
                self.cursor.execute(sql, value)
            else:
                self.cursor.execute(sql)
            self.conn.commit()
            result = [1, self.cursor.fetchall()]
        return result
