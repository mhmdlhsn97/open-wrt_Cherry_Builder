// --- Firmware Blobs ---

        async function refreshFirmwareBlobs() {
            try {
                const res = await fetch('/api/firmware_blobs');
                const data = await res.json();
                firmwareBlobStore = data.blobs || [];
                renderFirmwareBlobCheckboxes();
            } catch (err) {
                console.error('Failed to refresh firmware blobs:', err);
            }
        }

        async function uploadFirmwareBlob() {
            const fileInput = document.getElementById('firmwareBlobFile');
            const subfolderInput = document.getElementById('firmwareBlobSubfolder');
            const file = fileInput.files[0];
            if (!file) {
                appendOutput('Select a .bin/.fw firmware file first.');
                return;
            }
            const formData = new FormData();
            formData.append('file', file);
            formData.append('subfolder', subfolderInput.value);
            try {
                const res = await fetch('/api/firmware_blobs', { method: 'POST', body: formData });
                const result = await res.json();
                if (!res.ok) {
                    appendOutput(`ERROR uploading firmware blob: ${result.error}`);
                    return;
                }
                appendOutput(`Firmware blob uploaded: ${result.rel_path}`);
                fileInput.value = '';
                subfolderInput.value = '';
                await refreshFirmwareBlobs();
            } catch (err) {
                appendOutput(`ERROR: ${err.message}`);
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
            const q = document.getElementById('search_firmware_blobs').value.toLowerCase();
            let html = '';
            let count = 0;
            firmwareBlobStore.forEach(b => {
                const label = b.subfolder ? `${b.subfolder}/${b.name}` : b.name;
                if (q && !label.toLowerCase().includes(q) && !b.name.toLowerCase().includes(q)) return;
                count++;
                html += `
                <div class="form-check">
                    <input class="form-check-input" type="checkbox" value="${escapeAttr(b.rel_path)}" id="fw_blob_${count}" ${selectedFirmwareBlobs.has(b.rel_path) ? 'checked' : ''}>
                    <label class="form-check-label" for="fw_blob_${count}">
                        ${escapeHtml(label)} <span class="badge bg-light text-secondary border ms-2">(${b.size_bytes ? (b.size_bytes / 1024).toFixed(1) : 0} KB)</span>
                    </label>
                </div>`;
            });
            container.innerHTML = html || '<div class="text-muted small text-center">No firmware blobs match.</div>';
        }

        function filterFirmwareBlobs() {
            renderFirmwareBlobCheckboxes();
        }

        async function refreshMenuconfigPackages() {
            try {
                const params = new URLSearchParams({
                    repo_url: getInputValue('repo_url'),
                    branch: getInputValue('branch'),
                });
                const res = await fetch(`/api/repos_final/packages?${params}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.error || 'Failed to load repos_final packages');
                const pkgs = data.packages || [];
                document.getElementById('menuconfigPkgCount').textContent =
                    `${pkgs.length} package(s) available from repos_final/package/ and repos_final/feeds/`;
            } catch (err) {
                console.error('Failed to refresh menuconfig packages:', err);
                document.getElementById('menuconfigPkgCount').textContent = `ERROR: ${err.message}`;
            }
        }
