from dataclasses import dataclass, field
import re

DEFAULT_REPO_URL = "https://github.com/openwrt/openwrt.git"


@dataclass(frozen=True)
class BuildRequest:
    repo_url: str
    branch: str = "main"
    use_cherry_picks: bool = True
    cherry_pick_remote: str = ""
    cherry_pick_branch: str = ""
    cherry_pick_commits: tuple = ()
    target: str = ""
    subtarget: str = ""
    profile: str = ""
    device: str = ""
    packages: tuple = ()
    firmware_blobs: tuple = ()
    jobs: int = 4
    fresh_build: bool = False
    debug_l1: bool = False
    debug_l2: bool = False
    use_menuconfig_config: bool = False
    config_file: str = ""
    uploaded_config_path: str = ""
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload):
        payload = payload if isinstance(payload, dict) else {}
        repo_url = cls._clean_text(payload.get("repo_url"), DEFAULT_REPO_URL)
        use_cherry_picks = payload.get("use_cherry_picks", True)
        cherry_pick_remote = cls._clean_text(
            payload.get("cherry_pick_remote") if use_cherry_picks is not False else "",
            "",
        )
        jobs = cls._positive_int(payload.get("jobs"), 4)

        commits = (
            cls._string_list(payload.get("cherry_pick_commits"))
            if use_cherry_picks is not False else []
        )
        packages = cls._string_list(payload.get("packages"))
        firmware_blobs = cls._string_list(payload.get("firmware_blobs"))

        return cls(
            repo_url=repo_url,
            branch=cls._clean_text(payload.get("branch"), "main"),
            use_cherry_picks=use_cherry_picks,
            cherry_pick_remote=cherry_pick_remote,
            cherry_pick_branch=cls._clean_text(
                payload.get("cherry_pick_branch") if use_cherry_picks is not False else "",
                "",
            ),
            cherry_pick_commits=tuple(commits),
            target=cls._clean_text(payload.get("target"), ""),
            subtarget=cls._clean_text(payload.get("subtarget"), ""),
            profile=cls._clean_text(payload.get("profile"), ""),
            device=cls._clean_text(payload.get("device"), ""),
            packages=tuple(packages),
            firmware_blobs=tuple(firmware_blobs),
            jobs=jobs,
            fresh_build=bool(payload.get("fresh_build", False)),
            debug_l1=bool(payload.get("debug_l1", False)),
            debug_l2=bool(payload.get("debug_l2", False)),
            use_menuconfig_config=bool(payload.get("use_menuconfig_config", False)),
            config_file=cls._clean_text(payload.get("config_file"), ""),
            uploaded_config_path=cls._clean_text(payload.get("uploaded_config_path"), ""),
        )

    def to_dict(self):
        return {
            "repo_url": self.repo_url,
            "branch": self.branch,
            "use_cherry_picks": self.use_cherry_picks,
            "cherry_pick_remote": self.cherry_pick_remote,
            "cherry_pick_branch": self.cherry_pick_branch,
            "cherry_pick_commits": list(self.cherry_pick_commits),
            "target": self.target,
            "subtarget": self.subtarget,
            "profile": self.profile,
            "device": self.device,
            "packages": list(self.packages),
            "firmware_blobs": list(self.firmware_blobs),
            "jobs": self.jobs,
            "fresh_build": self.fresh_build,
            "debug_l1": self.debug_l1,
            "debug_l2": self.debug_l2,
            "use_menuconfig_config": self.use_menuconfig_config,
            "config_file": self.config_file,
            "uploaded_config_path": self.uploaded_config_path,
        }

    def validate(self):
        if not isinstance(self.use_cherry_picks, bool):
            raise ValueError("use_cherry_picks must be a boolean")
        if not self._valid_repo_url(self.repo_url):
            raise ValueError("Invalid main repository URL")
        if self.cherry_pick_remote and not self._valid_repo_url(self.cherry_pick_remote):
            raise ValueError("Invalid cherry-pick repository URL")
        if not self._valid_branch(self.branch):
            raise ValueError("Invalid branch name")
        if self.cherry_pick_branch and not self._valid_branch(self.cherry_pick_branch):
            raise ValueError("Invalid cherry-pick branch name")
        for commit in self.cherry_pick_commits:
            if not self._valid_commit(commit):
                raise ValueError(f"Invalid cherry-pick commit: {commit!r}")

    @staticmethod
    def _clean_text(value, default):
        if not isinstance(value, str):
            return default
        value = value.strip()
        return value or default

    @staticmethod
    def _positive_int(value, default):
        try:
            value = int(value)
            return value if 1 <= value <= 128 else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _string_list(value):
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, (list, tuple, set)):
            return []
        return list(dict.fromkeys(
            item.strip() for item in value if isinstance(item, str) and item.strip()
        ))

    @staticmethod
    def _valid_repo_url(value):
        if not isinstance(value, str):
            return False
        value = value.strip()
        if (
            not value
            or value.startswith("-")
            or "\n" in value
            or "\r" in value
            or "\0" in value
        ):
            return False
        if value.startswith("git@") and ":" in value:
            return True
        return value.startswith(("http://", "https://", "ssh://", "git://"))

    @staticmethod
    def _valid_branch(value):
        if not isinstance(value, str):
            return False
        value = value.strip()
        return (
            bool(value)
            and not value.startswith("-")
            and " " not in value
            and "\n" not in value
            and "\r" not in value
            and ".." not in value
        )

    @staticmethod
    def _valid_commit(value):
        if not isinstance(value, str):
            return False
        return re.fullmatch(r"[0-9a-fA-F]{7,64}", value.strip()) is not None
