import json
import hashlib
from datetime import datetime, timezone

class ConfigRegistry:
    """Manages frozen config rows. No run without a matching frozen config."""
    
    def __init__(self, db):
        self.db = db
        self._ensure_table()
    
    def _ensure_table(self):
        cursor = self.db.conn.cursor()
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS configs (
            config_id TEXT PRIMARY KEY,
            config_ver TEXT NOT NULL,
            config_hash TEXT NOT NULL,
            config_json TEXT NOT NULL,
            frozen_at_utc TEXT NOT NULL,
            approved_by TEXT DEFAULT 'user'
        )
        """)
        self.db.conn.commit()
    
    def compute_hash(self, config_dict):
        canonical = json.dumps(config_dict, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    
    def freeze(self, config_id, config_ver, config_dict):
        """Freeze a config. Raises if already frozen with different hash."""
        config_hash = self.compute_hash(config_dict)
        cursor = self.db.conn.cursor()
        
        cursor.execute("SELECT config_hash FROM configs WHERE config_id = ?", (config_id,))
        existing = cursor.fetchone()
        
        if existing:
            if existing[0] != config_hash:
                raise ValueError(f"Config {config_id} already frozen with different hash. Cannot modify.")
            return config_hash
        
        cursor.execute("""
        INSERT INTO configs (config_id, config_ver, config_hash, config_json, frozen_at_utc)
        VALUES (?, ?, ?, ?, ?)
        """, (config_id, config_ver, config_hash,
              json.dumps(config_dict, sort_keys=True, separators=(',', ':')),
              datetime.now(timezone.utc).isoformat()))
        self.db.conn.commit()
        return config_hash
    
    def verify(self, config_id, config_dict):
        """Verify a config matches its frozen hash. Raises if mismatch."""
        config_hash = self.compute_hash(config_dict)
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT config_hash FROM configs WHERE config_id = ?", (config_id,))
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"Config {config_id} not frozen. Refuse to run.")
        if row[0] != config_hash:
            raise ValueError(f"Config {config_id} hash mismatch. Frozen: {row[0]}, Got: {config_hash}")
        return True
