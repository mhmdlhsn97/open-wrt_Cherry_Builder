// --- Live filters for the target/subtarget/profile selects ---

function filterTargets() {
    const input = document.getElementById('search_target');
    renderTargetSelect(input ? input.value : '');
}

function filterSubtargets() {
    const input = document.getElementById('search_subtarget');
    renderSubtargetSelect(input ? input.value : '');
}

function filterProfiles() {
    const input = document.getElementById('search_profile');
    renderProfileSelect(input ? input.value : '');
}
