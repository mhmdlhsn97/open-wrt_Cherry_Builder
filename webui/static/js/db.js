let currentTable = 'builds';
        let currentPk = 'id';
        let currentOffset = 0;
        let currentTotal = 0;
        let currentRows = [];
        let selectedIds = new Set();
        const cellModal = new bootstrap.Modal(document.getElementById('cellModal'));

        function showAlert(msg, type = 'success') {
            const box = document.getElementById('alertBox');
            box.className = `alert alert-${type} alert-dismissible fade show mb-3`;
            box.innerHTML = `${escapeHtml(msg)}<button type="button" class="btn-close" onclick="this.parentElement.classList.add('d-none')"></button>`;
            box.classList.remove('d-none');
        }

        function formatBytes(bytes) {
            if (!bytes) return '0 B';
            const units = ['B', 'KB', 'MB', 'GB'];
            let i = 0;
            let n = bytes;
            while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
            return `${n.toFixed(i === 0 ? 0 : 2)} ${units[i]}`;
        }

        async function loadDbInfo() {
            try {
                const res = await fetch('/api/db/info');
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Failed to load DB info', 'danger'); return; }

                document.getElementById('dbFilePath').textContent = data.db_path;
                document.getElementById('dbHeaderPath').textContent = data.db_name;
                document.getElementById('dbFileSize').textContent = `Size: ${formatBytes(data.size_bytes)}`;
                document.getElementById('dbTotalRows').textContent = `Total Rows: ${data.total_rows}`;
                document.getElementById('dbFkStatus').textContent = data.foreign_keys_enabled
                    ? 'Cascade FK: ON (builds -> logs)'
                    : 'Cascade FK: OFF';
                document.getElementById('dbFkStatus').className = data.foreign_keys_enabled ? 'badge bg-success' : 'badge bg-danger';

                const tabs = document.getElementById('dbTableTabs');
                tabs.innerHTML = (data.tables || []).map(t => `
                    <button class="btn btn-sm ${t.name === currentTable ? 'btn-primary' : 'btn-outline-primary'}" onclick="selectTable('${t.name}')">
                        ${escapeHtml(t.name)} <span class="badge ${t.name === currentTable ? 'bg-light text-dark' : 'bg-secondary'} ms-1">${t.count}</span>
                    </button>
                `).join('');
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        function selectTable(table, resetSessionFilter = true) {
            currentTable = table;
            currentOffset = 0;
            selectedIds.clear();
            if (resetSessionFilter) {
                document.getElementById('sessionFilterInput').value = '';
            }
            updateSelectionUi();
            loadDbInfo();
            loadTableData();
        }

        function viewLinkedLogs(sessionId) {
            document.getElementById('sessionFilterInput').value = sessionId;
            document.getElementById('searchInput').value = '';
            selectTable('logs', false);
        }

        function applyFilters() {
            currentOffset = 0;
            selectedIds.clear();
            updateSelectionUi();
            loadTableData();
        }

        function changePage(dir) {
            const limit = parseInt(document.getElementById('limitSelect').value) || 100;
            const nextOffset = currentOffset + (dir * limit);
            if (nextOffset < 0 || nextOffset >= currentTotal) return;
            currentOffset = nextOffset;
            selectedIds.clear();
            updateSelectionUi();
            loadTableData();
        }

        async function loadTableData() {
            const limit = parseInt(document.getElementById('limitSelect').value) || 100;
            const order = document.getElementById('orderSelect').value;
            const search = document.getElementById('searchInput').value.trim();
            const sessionFilter = document.getElementById('sessionFilterInput').value.trim();

            document.getElementById('cascadeNotice').classList.toggle('d-none', currentTable !== 'builds');
            document.getElementById('sessionFilterInput').disabled = (currentTable === 'cherry_picks');

            const params = new URLSearchParams({
                limit: String(limit),
                offset: String(currentOffset),
                order,
            });
            if (search) params.set('search', search);
            if (sessionFilter && currentTable !== 'cherry_picks') params.set('session_id', sessionFilter);

            try {
                const res = await fetch(`/api/db/table/${currentTable}?${params.toString()}`);
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Failed to load table', 'danger'); return; }

                currentPk = data.primary_key || 'id';
                currentTotal = data.total_count || 0;
                currentRows = data.rows || [];
                const cols = data.columns || [];

                const head = document.getElementById('dbTableHead');
                const body = document.getElementById('dbTableBody');

                head.innerHTML = `<tr>
                    <th style="width: 36px;"><input type="checkbox" class="form-check-input" id="selectAllBox" onchange="toggleSelectAll(this.checked)"></th>
                    <th style="width: 120px;">Actions</th>
                    ${cols.map(c => `<th>${escapeHtml(c)}</th>`).join('')}
                </tr>`;

                if (currentRows.length === 0) {
                    body.innerHTML = `<tr><td colspan="${cols.length + 2}" class="text-center text-muted py-4">No rows found in "${escapeHtml(currentTable)}".</td></tr>`;
                } else {
                    body.innerHTML = currentRows.map((row, rIdx) => {
                        const pkVal = String(row[currentPk]);
                        const checked = selectedIds.has(pkVal) ? 'checked' : '';
                        const logsBtn = currentTable === 'builds'
                            ? `<button class="btn btn-xs btn-outline-info py-0 px-1 me-1" onclick="viewLinkedLogs('${escapeAttr(row.session_id)}')" title="View linked logs"><i class="fas fa-file-alt"></i></button>`
                            : '';
                        return `<tr>
                            <td><input type="checkbox" class="form-check-input row-check" value="${escapeAttr(pkVal)}" ${checked} onchange="toggleRowSelect('${escapeAttr(pkVal)}', this.checked)"></td>
                            <td class="text-nowrap">
                                ${logsBtn}
                                <button class="btn btn-xs btn-outline-danger py-0 px-1" onclick="deleteSingleRow('${escapeAttr(pkVal)}')" title="Delete row">
                                    <i class="fas fa-trash"></i>
                                </button>
                            </td>
                            ${cols.map(c => {
                                const raw = row[c] === null || row[c] === undefined ? '' : String(row[c]);
                                return `<td class="cell-preview small" onclick="inspectCell(${rIdx}, '${escapeAttr(c)}')" title="Click to inspect full value">${escapeHtml(raw)}</td>`;
                            }).join('')}
                        </tr>`;
                    }).join('');
                }

                const start = currentTotal === 0 ? 0 : currentOffset + 1;
                const end = Math.min(currentOffset + currentRows.length, currentTotal);
                document.getElementById('dbTableInfo').textContent = `Showing ${start}–${end} of ${currentTotal} row(s) in "${currentTable}"`;
                document.getElementById('prevPageBtn').disabled = currentOffset <= 0;
                document.getElementById('nextPageBtn').disabled = (currentOffset + limit) >= currentTotal;
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        function inspectCell(rowIdx, colName) {
            const row = currentRows[rowIdx];
            if (!row) return;
            document.getElementById('cellModalTitle').textContent = `${currentTable}.${colName}`;
            document.getElementById('cellModalBody').textContent = row[colName] === null || row[colName] === undefined ? '(NULL)' : String(row[colName]);
            cellModal.show();
        }

        function toggleSelectAll(checked) {
            selectedIds.clear();
            if (checked) {
                currentRows.forEach(r => selectedIds.add(String(r[currentPk])));
            }
            document.querySelectorAll('.row-check').forEach(cb => { cb.checked = checked; });
            updateSelectionUi();
        }

        function toggleRowSelect(pkVal, checked) {
            if (checked) selectedIds.add(pkVal);
            else selectedIds.delete(pkVal);
            updateSelectionUi();
        }

        function updateSelectionUi() {
            const count = selectedIds.size;
            document.getElementById('selectedCount').textContent = String(count);
            document.getElementById('deleteSelectedBtn').classList.toggle('d-none', count === 0);
        }

        async function deleteSingleRow(rowId) {
            const msg = currentTable === 'builds'
                ? 'Delete this build AND automatically delete all its linked logs & artifact?'
                : `Delete row ${rowId} from ${currentTable}?`;
            if (!confirm(msg)) return;

            try {
                const res = await fetch(`/api/db/row/${currentTable}/${encodeURIComponent(rowId)}`, { method: 'DELETE' });
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Delete failed', 'danger'); return; }
                selectedIds.delete(rowId);
                updateSelectionUi();
                const extra = data.cascade_logs_deleted !== undefined ? ` (cascade-deleted ${data.cascade_logs_deleted} linked log row(s))` : '';
                showAlert(`Deleted ${data.deleted} row(s) from "${currentTable}"${extra}.`);
                refreshAll();
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        async function deleteSelectedRows() {
            if (selectedIds.size === 0) return;
            const msg = currentTable === 'builds'
                ? `Delete ${selectedIds.size} selected build(s) AND all their linked logs?`
                : `Delete ${selectedIds.size} selected row(s) from ${currentTable}?`;
            if (!confirm(msg)) return;

            try {
                const ids = currentTable === 'builds'
                    ? Array.from(selectedIds)
                    : Array.from(selectedIds).map(v => /^\d+$/.test(v) ? Number(v) : v);
                const res = await fetch(`/api/db/delete_rows/${currentTable}`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ ids })
                });
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Bulk delete failed', 'danger'); return; }
                selectedIds.clear();
                updateSelectionUi();
                const extra = data.cascade_logs_deleted ? ` (cascade-deleted ${data.cascade_logs_deleted} linked log row(s))` : '';
                showAlert(`Deleted ${data.deleted} row(s) from "${currentTable}"${extra}.`);
                refreshAll();
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        async function clearCurrentTable() {
            const msg = currentTable === 'builds'
                ? 'Clear ALL rows from "builds"? This will automatically cascade-delete ALL logs and firmware artifacts!'
                : `Clear ALL rows from "${currentTable}"?`;
            if (!confirm(msg)) return;

            try {
                const res = await fetch(`/api/db/clear_table/${currentTable}`, { method: 'POST' });
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Clear table failed', 'danger'); return; }
                selectedIds.clear();
                currentOffset = 0;
                updateSelectionUi();
                const extra = data.cascade_logs_deleted ? ` and cascade-deleted ${data.cascade_logs_deleted} linked log row(s)` : '';
                showAlert(`Cleared ${data.deleted} row(s) from "${currentTable}"${extra}.`);
                refreshAll();
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        async function deleteOldLogs() {
            const days = parseInt(document.getElementById('pruneDays').value) || 0;
            if (!confirm(`Delete builds and logs older than ${days} day(s)?`)) return;
            try {
                const res = await fetch('/api/delete_old_logs', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ days })
                });
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Failed to prune old records', 'danger'); return; }
                showAlert(`Deleted ${data.builds_deleted} build(s) and ${data.logs_deleted} log row(s).`);
                refreshAll();
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        async function vacuumDb() {
            try {
                const res = await fetch('/api/db/vacuum', { method: 'POST' });
                const data = await res.json();
                if (!res.ok) { showAlert(data.error || 'Vacuum failed', 'danger'); return; }
                showAlert(`Database vacuumed. Current file size: ${formatBytes(data.size_bytes)}.`);
                loadDbInfo();
            } catch (err) {
                showAlert(err.message, 'danger');
            }
        }

        function refreshAll() {
            loadDbInfo();
            loadTableData();
        }

        function escapeHtml(s) {
            return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function escapeAttr(s) {
            return String(s ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/"/g, '&quot;');
        }

        // Check URL params for deep links (e.g. /db?table=logs&session_id=...)
        const urlParams = new URLSearchParams(window.location.search);
        const initTable = urlParams.get('table');
        const initSid = urlParams.get('session_id');
        if (initTable && ['builds', 'logs', 'cherry_picks'].includes(initTable)) {
            currentTable = initTable;
        }
        if (initSid) {
            document.getElementById('sessionFilterInput').value = initSid;
        }

        refreshAll();
