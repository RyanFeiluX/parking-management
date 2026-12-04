import sys
import os
import json
import shutil
from pathlib import Path

DATA_DIR_NAME = "parkman"
LEGACY_DIR_NAME = "停车费管理系统"

def get_data_dir():
    """获取应用资源目录（静态文件、模板等）"""
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def get_user_data_dir():
    """获取用户数据目录（数据库、配置文件等，卸载后保留）"""
    if getattr(sys, 'frozen', False):
        return Path(os.environ.get('APPDATA', Path.home())) / DATA_DIR_NAME
    return Path(__file__).resolve().parent.parent / 'data'

def migrate_legacy_user_data(base_dir=None):
    """Copy DB/config from the legacy Chinese-named directory once."""
    if base_dir is None:
        if not getattr(sys, 'frozen', False):
            return
        base_dir = os.environ.get('APPDATA', str(Path.home()))
    base = Path(base_dir)
    legacy_dir = base / LEGACY_DIR_NAME
    target_dir = base / DATA_DIR_NAME
    if not legacy_dir.is_dir() or legacy_dir == target_dir:
        return
    os.makedirs(target_dir, exist_ok=True)
    for name in ('parking.db', 'config.json'):
        source = legacy_dir / name
        target = target_dir / name
        if source.is_file() and not target.exists():
            try:
                shutil.copy2(source, target)
            except OSError as exc:
                print(f"[迁移] 复制 {source} 失败: {exc}")

def ensure_user_data_dir():
    """确保用户数据目录存在"""
    path = get_user_data_dir()
    os.makedirs(path, exist_ok=True)
    return path

def get_db_path():
    """获取默认数据库路径"""
    return get_user_data_dir() / 'parking.db'

def get_config_path():
    """获取配置文件路径"""
    return get_user_data_dir() / 'config.json'

def load_config():
    """加载配置文件"""
    config_path = get_config_path()
    if config_path.exists():
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    return {}

def save_config(config):
    """保存配置文件"""
    config_path = get_config_path()
    with open(config_path, 'w', encoding='utf-8') as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
