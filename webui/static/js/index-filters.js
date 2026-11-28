// --- Search filters for target/subtarget/profile dropdowns ---

        function filterTargets() {
            const q = document.getElementById('search_target').value.toLowerCase();
            const sel = document.getElementById('input_target');
            sel.innerHTML = origTargetHtml;
            if (q) {
                Array.from(sel.options).forEach(opt => {
                    if (opt.value && !opt.value.toLowerCase().includes(q)) {
                        opt.style.display = 'none';
                    } else {
                        opt.style.display = '';
                    }
                });
            }
        }

        function filterSubtargets() {
            const q = document.getElementById('search_subtarget').value.toLowerCase();
            const sel = document.getElementById('input_subtarget');
            sel.innerHTML = origSubtargetHtml;
            if (q) {
                Array.from(sel.options).forEach(opt => {
                    if (opt.value && !opt.value.toLowerCase().includes(q)) {
                        opt.style.display = 'none';
                    } else {
                        opt.style.display = '';
                    }
                });
            }
        }

        function filterProfiles() {
            const q = document.getElementById('search_profile').value.toLowerCase();
            const sel = document.getElementById('input_profile');
            sel.innerHTML = origProfileHtml;
            if (q) {
                Array.from(sel.options).forEach(opt => {
                    if (opt.value && !opt.value.toLowerCase().includes(q)) {
                        opt.style.display = 'none';
                    } else {
                        opt.style.display = '';
                    }
                });
            }
        }
