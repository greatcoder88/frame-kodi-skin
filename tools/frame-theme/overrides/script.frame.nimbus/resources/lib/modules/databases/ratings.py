from contextlib import closing
import sqlite3
import datetime as dt
from datetime import datetime, timedelta
import json
import time
from typing import Optional, Tuple, Dict, Any
from ..config import RATINGS_DATABASE_PATH, CACHE_DURATION_DAYS, EMPTY_RATINGS
import xbmcgui, xbmcvfs


class RatingsDatabase:
    def __init__(self):
        self.db_path = RATINGS_DATABASE_PATH
        self._initialize_database()

    def _initialize_database(self) -> None:
        """Create database tables if they don't exist."""
        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ratings (
                    imdb_id TEXT,
                    tmdb_id TEXT,
                    ratings TEXT,
                    last_updated TIMESTAMP,
                    PRIMARY KEY (imdb_id, tmdb_id)
                )
            """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ratings_tmdb_id ON ratings (tmdb_id)")
            conn.execute("CREATE TABLE IF NOT EXISTS ratings_cache_state (id INTEGER PRIMARY KEY, generation INTEGER NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO ratings_cache_state VALUES (1, 0)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS id_mappings (
                    title TEXT,
                    year TEXT,
                    media_type TEXT,
                    imdb_id TEXT,
                    tmdb_id TEXT,
                    last_updated TIMESTAMP,
                    PRIMARY KEY (title, year, media_type)
                )
            """
            )

    def datetime_workaround(self, data, str_format):
        try:
            datetime_object = dt.datetime.strptime(data, str_format)
        except:
            datetime_object = dt.datetime(*(time.strptime(data, str_format)[0:6]))
        return datetime_object

    def get_cached_ratings(self, id_to_check: str, media_type: str) -> Optional[Dict[str, Any]]:
        """Get cached ratings if they exist and are not expired."""
        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn, conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT ratings, last_updated FROM ratings
                WHERE imdb_id=? OR tmdb_id=?
                ORDER BY last_updated DESC LIMIT 1
                """,
                (id_to_check, f"{media_type}:{id_to_check}"),
            )
            result = cursor.fetchone()

            if result:
                ratings_data, last_updated = result
                last_updated_date = self.datetime_workaround(
                    last_updated, "%Y-%m-%d %H:%M:%S.%f"
                )
                if dt.datetime.now() - last_updated_date < dt.timedelta(
                    days=CACHE_DURATION_DAYS
                ):
                    return json.loads(ratings_data)
        return None

    def cache_generation(self) -> int:
        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn:
            return self._read_generation(conn)

    @staticmethod
    def _read_generation(conn) -> int:
        return conn.execute("SELECT generation FROM ratings_cache_state WHERE id=1").fetchone()[0]

    def update_ratings(self, primary_id: str, media_type: str, result: Dict[str, Any],
                       generation: Optional[int] = None) -> bool:
        """Update or insert ratings data, using primary_id as fallback."""
        imdb_id = result.get("imdbid") or (primary_id if primary_id.startswith("tt") else "")
        tmdb_id = result.get("tmdbid") or (primary_id if primary_id.isdigit() else "")
        if not imdb_id and not tmdb_id:
            return False
        # The numeric ID alone cannot distinguish a movie from a TV show.
        # Older rows are still safe to read by their IMDb ID.
        tmdb_id = f"{media_type}:{tmdb_id}" if tmdb_id else ""

        # Create a clean copy of the ratings data without IDs
        ratings_data = result.copy()
        ratings_data.pop("imdbid", None)
        ratings_data.pop("tmdbid", None)

        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn, conn:
            if generation is not None:
                conn.execute("BEGIN IMMEDIATE")
                if generation != self._read_generation(conn):
                    return False
            conn.execute(
                """
                INSERT OR REPLACE INTO ratings (imdb_id, tmdb_id, ratings, last_updated)
                VALUES (?, ?, ?, ?)
                """,
                (imdb_id, tmdb_id, json.dumps(ratings_data), datetime.now()),
            )
        return True

    def get_cached_ids(
        self, title: str, year: str, media_type: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """Get cached ID mappings."""
        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn, conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT imdb_id, tmdb_id FROM id_mappings
                WHERE title=? AND year=? AND media_type=?
                """,
                (title, str(year) if year else "", media_type),
            )
            result = cursor.fetchone()
            return result if result else (None, None)

    def cache_ids(
        self,
        title: str,
        year: str,
        media_type: str,
        imdb_id: Optional[str],
        tmdb_id: Optional[str],
    ) -> None:
        """Cache ID mappings."""
        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn, conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR REPLACE INTO id_mappings
                (title, year, media_type, imdb_id, tmdb_id, last_updated)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    title,
                    str(year) if year else "",
                    media_type,
                    imdb_id,
                    tmdb_id,
                    datetime.now(),
                ),
            )

    def delete_all_ratings(self):
        with closing(sqlite3.connect(self.db_path, timeout=60)) as conn, conn:
            conn.execute("UPDATE ratings_cache_state SET generation=generation+1 WHERE id=1")
            conn.execute("DELETE FROM ratings")
            generation = self._read_generation(conn)
        home = xbmcgui.Window(10000)
        # Hide the current snapshot before removing its individual fields.
        home.setProperty("FrameRatingsCacheGeneration", str(generation))
        home.clearProperty("nimbus.frameRatingPath")
        for key in EMPTY_RATINGS:
            home.clearProperty(f"nimbus.{key}")
        xbmcgui.Dialog().ok("Frame", "Ratings cache cleared.")
