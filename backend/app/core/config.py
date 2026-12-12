"""配置中心：环境变量 → Pydantic Settings。

MVP 说明：
- 生成 provider 默认 deepseek，未配置 Key 时降级为本地 echo（无外部依赖可跑通闭环）。
- 嵌入/重排为可选能力，未配置时检索降级纯 BM25。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]  # backend/


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 服务
    app_name: str = "课程培养方案 RAG 问答系统 (MVP)"
    debug: bool = True

    # 数据库与索引
    db_path: str = str(BASE_DIR / "data" / "curriculum.db")
    data_dir: str = str(BASE_DIR / "data")

    # 生成
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    gen_model: str = "deepseek-chat"
    gen_temperature: float = 0.1
    gen_max_tokens: int = 800

    # 拒答阈值
    gate1_min_score: float = 0.35

    # 管理端令牌
    admin_token: str = "change-me"

    # 教务系统成绩单爬取（Tabbit CLI）
    # 留空时自动探测：%LOCALAPPDATA%\Tabbit\LocalAgent\bin\tabbit-cli.exe
    tabbit_cli: str = ""
    # 教务系统登录页（前端「跳转登录」按钮目标）
    cas_login_url: str = "https://cas.ncu.edu.cn:8443/cas/login"
    # 教务系统主站（融合门户点击进入后打开的教务系统域名）
    jw_host: str = "jwpt.ncu.edu.cn"
    # 教务系统「课程成绩查询」页（含课程编号的成绩表格，进入后需点「查询」加载数据）
    jw_cjcx_url: str = "https://jwpt.ncu.edu.cn/jsxsd/kscj/cjcx_frm"

    @property
    def db_dir(self) -> Path:
        p = Path(self.db_path).parent
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()
