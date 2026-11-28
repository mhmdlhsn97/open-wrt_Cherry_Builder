import threading


PENDING = "pending"
QUEUED = "queued"
STARTING = "starting"
CLONING = "cloning"
CHERRY_PICKING = "cherry_picking"
PREPARING_REPOS_FINAL = "preparing_repos_final"
UPDATING_FEEDS = "updating_feeds"
CONFIGURING = "configuring"
BUILDING = "building"
COMPLETED = "completed"
FAILED = "failed"
STOPPED = "stopped"

ACTIVE_STATUSES = {
    STARTING,
    CLONING,
    CHERRY_PICKING,
    PREPARING_REPOS_FINAL,
    UPDATING_FEEDS,
    CONFIGURING,
    BUILDING,
}

TERMINAL_STATUSES = {COMPLETED, FAILED, STOPPED}


TRANSITIONS = {
    PENDING: {
        QUEUED,
        STARTING,
        CLONING,
        CHERRY_PICKING,
        PREPARING_REPOS_FINAL,
        UPDATING_FEEDS,
        CONFIGURING,
        BUILDING,
        COMPLETED,
        STOPPED,
        FAILED,
    },
    QUEUED: {STARTING, STOPPED, FAILED},
    STARTING: {
        CLONING,
        CHERRY_PICKING,
        PREPARING_REPOS_FINAL,
        UPDATING_FEEDS,
        CONFIGURING,
        BUILDING,
        COMPLETED,
        FAILED,
        STOPPED,
    },
    CLONING: {CHERRY_PICKING, PREPARING_REPOS_FINAL, FAILED, STOPPED},
    CHERRY_PICKING: {PREPARING_REPOS_FINAL, FAILED, STOPPED},
    PREPARING_REPOS_FINAL: {UPDATING_FEEDS, FAILED, STOPPED},
    UPDATING_FEEDS: {CONFIGURING, FAILED, STOPPED},
    CONFIGURING: {BUILDING, FAILED, STOPPED},
    BUILDING: {COMPLETED, FAILED, STOPPED},
    COMPLETED: set(),
    FAILED: set(),
    STOPPED: set(),
}


class InvalidBuildTransition(ValueError):
    pass


class BuildStateMachine:
    def __init__(self, initial_status=PENDING):
        self.status = initial_status
        self._lock = threading.RLock()
        self.history = []

    def transition(self, new_status):
        with self._lock:
            if new_status == self.status:
                return self.status
            if new_status not in TRANSITIONS.get(self.status, set()):
                raise InvalidBuildTransition(
                    f"Cannot transition build from '{self.status}' to '{new_status}'"
                )
            previous = self.status
            self.status = new_status
            self.history.append((previous, new_status))
            return new_status
