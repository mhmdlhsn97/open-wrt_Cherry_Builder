const BUILD_DRAFT_KEY = 'openwrt-builder-draft-v1';

function readBuildDraft() {
    try {
        const value = sessionStorage.getItem(BUILD_DRAFT_KEY);
        if (!value) return null;

        const draft = JSON.parse(value);
        return draft && typeof draft === 'object' && !Array.isArray(draft) ? draft : null;
    } catch (error) {
        console.error('Failed to read saved build draft:', error);
        return null;
    }
}

function writeBuildDraft(draft) {
    try {
        sessionStorage.setItem(BUILD_DRAFT_KEY, JSON.stringify(draft));
        return true;
    } catch (error) {
        console.error('Failed to save build draft:', error);
        return false;
    }
}

function mergeBuildDraft(updates) {
    return writeBuildDraft({
        ...(readBuildDraft() || {}),
        ...updates,
        updated_at: new Date().toISOString(),
    });
}
