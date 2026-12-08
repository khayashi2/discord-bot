/**
 * Tier List page.
 *
 * State-driven like the Member Timeline: render() rebuilds the sidebar (the
 * Unranked Members) and the S–F tier rows from `state`. Every change replaces
 * the whole current list in state and is saved as one snapshot through
 * PUT /api/tier-lists/{id}/placements; the shared saver keeps saves in order
 * and rolls a failed one back to the last snapshot the server confirmed.
 */
(function () {
    "use strict";

    var MS = window.MemberSidebar;
    var el = MS.el;
    var STORAGE_KEY = "tier-list-selected";
    var GROUP = "tiers";

    var raw = JSON.parse(document.getElementById("tier-data").dataset.tiers);
    var TIERS = raw.tiers;
    var state = {
        members: raw.members,
        membersById: {},
        lists: raw.lists, // [{id, name}]
        currentId: null,
        tiers: null, // {S: [memberId, ...], ...} for the current list; null while loading
    };
    state.members.forEach(function (m) {
        state.membersById[m.id] = m;
    });

    var sidebarEl = document.getElementById("sidebar-groups");
    var boardEl = document.getElementById("board");
    var searchEl = document.getElementById("member-search");
    var filterEl = document.getElementById("member-filter");
    var listSelect = document.getElementById("list-select");
    var newBtn = document.getElementById("list-new");
    var renameBtn = document.getElementById("list-rename");
    var deleteBtn = document.getElementById("list-delete");
    var nameForm = document.getElementById("list-name-form");
    var nameInput = document.getElementById("list-name");
    var nameSubmit = document.getElementById("list-name-submit");
    var nameCancel = document.getElementById("list-name-cancel");
    var exportBtn = document.getElementById("export-btn");
    var status = MS.createSaveStatus(document.getElementById("save-status"));
    var sortables = [];
    var loadToken = 0; // bumps on every load, so only the newest response applies
    var dragging = false; // a render mid-drag would destroy the active Sortable
    var renderQueued = false;

    /** A copy of `tiers` with every Tier present. */
    function cloneTiers(tiers) {
        var copy = {};
        TIERS.forEach(function (tier) {
            copy[tier] = ((tiers && tiers[tier]) || []).slice();
        });
        return copy;
    }

    function currentList() {
        for (var i = 0; i < state.lists.length; i++) {
            if (state.lists[i].id === state.currentId) return state.lists[i];
        }
        return null;
    }

    // ---- Saving ------------------------------------------------------------
    var saver = MS.createSaver({
        status: status,
        send: function (listId, tiers) {
            return MS.fetchJson("/api/tier-lists/" + listId + "/placements", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tiers: tiers }),
            });
        },
        restore: function (listId, tiers) {
            // Another list is showing: it is reloaded from the server anyway.
            if (listId !== state.currentId) return;
            state.tiers = cloneTiers(tiers);
            render();
        },
    });

    /** Show `next` at once, then save it as the current list's placements. */
    function commit(next) {
        state.tiers = next;
        render();
        saver.save(state.currentId, cloneTiers(next));
    }

    function unrank(memberId) {
        var next = cloneTiers(state.tiers);
        TIERS.forEach(function (tier) {
            next[tier] = next[tier].filter(function (id) {
                return id !== memberId;
            });
        });
        commit(next);
    }

    // ---- Rendering ---------------------------------------------------------
    function renderSidebar() {
        var ranked = new Set();
        if (state.tiers) {
            TIERS.forEach(function (tier) {
                state.tiers[tier].forEach(function (id) {
                    ranked.add(id);
                });
            });
        }
        var unranked = state.members.filter(function (m) {
            return !ranked.has(m.id);
        });
        MS.render(sidebarEl, unranked, {
            search: searchEl,
            filter: filterEl,
            emptyText: unranked.length ? "No Members match." : "Everyone is ranked.",
        });
        // Keep somewhere to drop a Member back even when no cards are listed.
        if (state.tiers && !sidebarEl.querySelector(".sidebar-list")) {
            sidebarEl.appendChild(el("ul", "member-list sidebar-list drop-only"));
        }
    }

    function buildTierCard(m, rank) {
        var card = el("li", "member-card tier-card");
        card.dataset.memberId = m.id;
        card.title = m.display_name + (m.departed ? " (Left)" : "");
        card.appendChild(el("span", "tier-rank", String(rank)));
        card.appendChild(MS.buildAvatar(m));
        card.appendChild(el("div", "member-name", m.display_name));

        var remove = el("button", "card-remove", "×");
        remove.type = "button";
        remove.setAttribute("aria-label", "Unrank " + m.display_name);
        remove.addEventListener("click", function (e) {
            e.stopPropagation();
            unrank(m.id);
        });
        card.appendChild(remove);
        return card;
    }

    function renderBoard() {
        boardEl.replaceChildren();
        // Export PDF needs a loaded list.
        exportBtn.disabled = !(state.lists.length && state.tiers);
        if (!state.lists.length) {
            boardEl.appendChild(
                el("div", "tier-empty-state", "Create a tier list to start ranking Members.")
            );
            return;
        }
        if (!state.tiers) {
            boardEl.appendChild(el("div", "tier-empty-state", "Loading…"));
            return;
        }
        TIERS.forEach(function (tier) {
            var ids = state.tiers[tier];
            var row = el("section", "tier-row");
            var label = el("div", "tier-label tier-" + tier);
            label.appendChild(el("span", "tier-letter", tier));
            label.appendChild(el("span", "tier-count", ids.length.toLocaleString()));
            row.appendChild(label);

            var list = el("ul", "tier-items");
            list.dataset.tier = tier;
            list.setAttribute("aria-label", tier + " tier");
            ids.forEach(function (id, i) {
                list.appendChild(buildTierCard(state.membersById[id], i + 1));
            });
            row.appendChild(list);
            boardEl.appendChild(row);
        });
    }

    function memberIdsIn(list) {
        return Array.prototype.map
            .call(list.querySelectorAll(":scope > .member-card"), function (card) {
                return card.dataset.memberId;
            })
            .filter(Boolean);
    }

    function handleEnd(evt) {
        dragging = false;
        var toTier = evt.to.dataset.tier;
        var fromTier = evt.from.dataset.tier;
        var unchanged = evt.from === evt.to && evt.oldIndex === evt.newIndex;
        if (unchanged || (!toTier && !fromTier)) {
            if (renderQueued) render();
            return;
        }
        // Sortable has already moved the card, so the DOM holds the new order.
        var next = cloneTiers(state.tiers);
        if (toTier) next[toTier] = memberIdsIn(evt.to);
        if (fromTier && evt.from !== evt.to) next[fromTier] = memberIdsIn(evt.from);
        // Defer so Sortable finishes its own DOM work before render() replaces it.
        setTimeout(function () {
            commit(next);
        }, 0);
    }

    function initSortables() {
        sortables.forEach(function (s) {
            s.destroy();
        });
        sortables = [];
        if (!state.tiers) return;
        var common = {
            delay: 150,
            delayOnTouchOnly: true,
            animation: 120,
            draggable: ".member-card",
            filter: ".card-remove",
            preventOnFilter: false,
            onStart: function () {
                dragging = true;
            },
            onEnd: handleEnd,
        };
        sidebarEl.querySelectorAll(".sidebar-list").forEach(function (list) {
            sortables.push(
                Sortable.create(
                    list,
                    Object.assign({}, common, {
                        sort: false,
                        group: {
                            name: GROUP,
                            pull: true,
                            put: function (to, from) {
                                // Accept only ranked cards (= unrank).
                                return from.el.classList.contains("tier-items");
                            },
                        },
                    })
                )
            );
        });
        boardEl.querySelectorAll(".tier-items").forEach(function (list) {
            sortables.push(
                Sortable.create(
                    list,
                    Object.assign({}, common, {
                        sort: true,
                        group: { name: GROUP, pull: true, put: true },
                    })
                )
            );
        });
    }

    function render() {
        if (dragging) {
            renderQueued = true;
            return;
        }
        renderQueued = false;
        var sidebarScroll = sidebarEl.scrollTop;
        renderSidebar();
        renderBoard();
        initSortables();
        sidebarEl.scrollTop = sidebarScroll;
    }

    // ---- Lists -------------------------------------------------------------
    function renderToolbar() {
        listSelect.replaceChildren();
        state.lists.forEach(function (list) {
            var option = el("option", null, list.name);
            option.value = String(list.id);
            listSelect.appendChild(option);
        });
        if (state.currentId !== null) listSelect.value = String(state.currentId);
        listSelect.disabled = !state.lists.length;
        renameBtn.disabled = deleteBtn.disabled = state.currentId === null;
    }

    function selectList(id) {
        state.currentId = id;
        state.tiers = null;
        if (id === null) localStorage.removeItem(STORAGE_KEY);
        else localStorage.setItem(STORAGE_KEY, String(id));
        renderToolbar();
        render();
        if (id === null) return;

        var token = ++loadToken;
        // Wait for this list's own pending saves so the load can't be stale.
        saver
            .idle(id)
            .then(function () {
                return MS.fetchJson("/api/tier-lists/" + id);
            })
            .then(function (data) {
                if (token !== loadToken) return;
                var tiers = cloneTiers(data.tiers);
                // Bots and unknown IDs can't be ranked (the API would reject them).
                TIERS.forEach(function (tier) {
                    tiers[tier] = tiers[tier].filter(function (memberId) {
                        return state.membersById[memberId];
                    });
                });
                saver.confirm(id, cloneTiers(tiers));
                state.tiers = tiers;
                render();
            })
            .catch(function (err) {
                if (token !== loadToken) return;
                if (err.status === 404) {
                    removeList(id);
                    status.error("That tier list no longer exists.");
                } else {
                    status.error("Couldn’t load the tier list.");
                }
            });
    }

    function removeList(id) {
        state.lists = state.lists.filter(function (list) {
            return list.id !== id;
        });
        selectList(state.lists.length ? state.lists[0].id : null);
    }

    function openNameForm(mode) {
        nameForm.dataset.mode = mode;
        nameInput.value = mode === "rename" ? currentList().name : "";
        nameSubmit.textContent = mode === "rename" ? "Rename" : "Create";
        nameForm.hidden = false;
        nameInput.focus();
        nameInput.select();
    }

    function closeNameForm() {
        nameForm.hidden = true;
    }

    nameForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var name = nameInput.value.trim();
        if (!name) return;
        var renaming = nameForm.dataset.mode === "rename";
        var listId = state.currentId;
        MS.fetchJson(renaming ? "/api/tier-lists/" + listId : "/api/tier-lists", {
            method: renaming ? "PATCH" : "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: name }),
        })
            .then(function (data) {
                closeNameForm();
                if (renaming) {
                    var list = state.lists.find(function (l) {
                        return l.id === data.id;
                    });
                    if (list) list.name = data.name;
                    renderToolbar();
                } else {
                    state.lists.push({ id: data.id, name: data.name });
                    selectList(data.id);
                }
            })
            .catch(function (err) {
                if (renaming && err.status === 404) {
                    // Deleted elsewhere (e.g. another tab): drop it here too.
                    closeNameForm();
                    removeList(listId);
                    status.error("That tier list no longer exists.");
                    return;
                }
                status.error(err.message || "Couldn’t save the name.");
            });
    });

    nameCancel.addEventListener("click", closeNameForm);
    nameInput.addEventListener("keydown", function (e) {
        if (e.key === "Escape") closeNameForm();
    });
    newBtn.addEventListener("click", function () {
        openNameForm("new");
    });
    renameBtn.addEventListener("click", function () {
        if (currentList()) openNameForm("rename");
    });
    deleteBtn.addEventListener("click", function () {
        var list = currentList();
        if (!list) return;
        if (!window.confirm("Delete the tier list “" + list.name + "”? This can’t be undone.")) {
            return;
        }
        MS.fetchJson("/api/tier-lists/" + list.id, { method: "DELETE" })
            .then(function () {
                removeList(list.id);
            })
            .catch(function () {
                status.error("Couldn’t delete the tier list.");
            });
    });
    listSelect.addEventListener("change", function () {
        closeNameForm();
        selectList(Number(listSelect.value));
    });

    MS.bindControls(searchEl, filterEl, render);
    MS.bindExportMenu(
        exportBtn,
        document.getElementById("export-options"),
        status,
        function () {
            return state.currentId === null
                ? null
                : "/tier-list/" + state.currentId + "/export";
        },
        // Wait for this list's pending saves so the export matches the board.
        function () {
            return state.currentId === null ? null : saver.idle(state.currentId);
        }
    );

    var stored = Number(localStorage.getItem(STORAGE_KEY));
    var initial = state.lists.some(function (list) {
        return list.id === stored;
    })
        ? stored
        : state.lists.length
        ? state.lists[0].id
        : null;
    selectList(initial);
    if (initial === null && !raw.error) openNameForm("new");
})();
