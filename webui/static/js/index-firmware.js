// --- Firmware blobs & package count ---

async function refreshFirmwareBlobs() {
    try {
        const res = await fetch('/api/firmware_blobs');
        const data = await res.json();
        firmwareBlobStore = Array.isArray(data.blobs) ? data.blobs : [];

        // Drop selections whose files no longer exist.
        const available = new Set(firmwareBlobStore.map(b => b.rel_path));
        Array.from(selectedFirmwareBlobs).forEach(rel => {
            if (!available.has(rel)) selectedFirmwareBlobs.delete(rel);
        });
        renderFirmwareBlobCheckboxes();
    } catch (err) {
        console.error('Failed to refresh firmware blobs:', err);
    }
}

async function uploadFirmwareBlob() {
    const fileInput = document.getElementById('firmwareBlobFile');
    const subfolderInput = document.getElementById('firmwareBlobSubfolder');
    const file = fileInput && fileInput.files ? fileInput.files[0] : null;
    if (!file) {
        appendOutput('Select a .bin / .fw firmware file first.');
        return;
    }
    const formData = new FormData();
    formData.append('file', file);
    formData.append('subfolder', subfolderInput ? subfolderInput.value : '');
    try {
        const res = await fetch('/api/firmware_blobs', { method: 'POST', body: formData });
        const result = await res.json();
        if (!res.ok) {
            appendOutput(`ERROR uploading firmware blob: ${result.error || 'unknown error'}`);
            return;
        }
        appendOutput(`Firmware blob uploaded: ${result.rel_path}`);
        if (fileInput) fileInput.value = '';
        if (subfolderInput) subfolderInput.value = '';
        await refreshFirmwareBlobs();
    } catch (err) {
        appendOutput(`ERROR uploading firmware blob: ${err.message}`);
    }
}

function getSelectedFirmwareBlobs() {
    document.querySelectorAll('#firmwareBlobList input[type="checkbox"]').forEach(cb => {
        if (cb.checked) selectedFirmwareBlobs.add(cb.value);
        else selectedFirmwareBlobs.delete(cb.value);
    });
    return Array.from(selectedFirmwareBlobs);
}

function renderFirmwareBlobCheckboxes() {
    document.querySelectorAll('#firmwareBlobList input[type="checkbox"]:checked').forEach(cb => {
        selectedFirmwareBlobs.add(cb.value);
    });

    const container = document.getElementById('firmwareBlobList');
    const search = document.getElementById('search_firmware_blobs');
    const countBadge = document.getElementById('firmwareBlobCount');

    if (countBadge) {
        countBadge.textContent = `${selectedFirmwareBlobs.size} / ${firmwareBlobStore.length}`;
    }
    if (!container) return;

    const query = (search ? search.value : '').trim().toLowerCase();
    let html = '';
    let rendered = 0;

    firmwareBlobStore.forEach(blob => {
        const label = blob.subfolder ? `${blob.subfolder}/${blob.name}` : blob.name;
        if (query && !label.toLowerCase().includes(query)) return;
        rendered += 1;
        const size = blob.size_bytes ? `${(blob.size_bytes / 1024).toFixed(1)} KB` : '';
        html += `
            <div class="form-check">
                <input class="form-check-input" type="checkbox" value="${escapeAttr(blob.rel_path)}" id="fw_blob_${rendered}"
                       ${selectedFirmwareBlobs.has(blob.rel_path) ? 'checked' : ''}>
                <label class="form-check-label d-flex justify-content-between gap-2" for="fw_blob_${rendered}">
                    <span class="text-truncate">${escapeHtml(label)}</span>
                    ${size ? `<span class="badge text-bg-light border">${size}</span>` : ''}
                </label>
            </div>`;
    });

    if (firmwareBlobStore.length === 0) {
        container.innerHTML = '<div class="text-muted small text-center py-3">No firmware blobs uploaded yet.</div>';
    } else if (rendered === 0) {
        container.innerHTML = '<div class="text-muted small text-center py-3">No blobs match this filter.</div>';
    } else {
        container.innerHTML = html;
    }

    if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
}

function filterFirmwareBlobs() {
    renderFirmwareBlobCheckboxes();
}

async function refreshMenuconfigPackages() {
    const el = document.getElementById('menuconfigPkgCount');
    if (!el) return;
    const params = new URLSearchParams({
        repo_url: getInputValue('repo_url'),
        branch: getInputValue('branch'),
    });
    try {
        const res = await fetch(`/api/repos_final/packages?${params.toString()}`);
        const data = await res.json();
        if (!res.ok) {
            el.className = 'small text-muted mt-1';
            el.textContent = 'Prepare the source tree to load the package list.';
            return;
        }
        const pkgs = data.packages || [];
        el.className = 'small text-muted mt-1';
        el.textContent = `${pkgs.length} package(s) discovered in repos_final (package/ and feeds/).`;
    } catch (err) {
        el.className = 'small text-danger mt-1';
        el.textContent = `Could not load package list: ${err.message}`;
    }
}
