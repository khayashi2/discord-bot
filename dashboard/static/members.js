/**
 * Member Timeline page.
 *
 * State-driven: the server data is parsed once into `state`; render() rebuilds
 * the sidebar and board from it. Changes are applied to state optimistically
 * and saved through the shared MemberSidebar saver, which rolls back failures.
 * All DOM is built with createElement/textContent because names and notes are
 * user-controlled.
 */
(function () {
    "use strict";

    var MS = window.MemberSidebar;
    var el = MS.el;

    var STATUSES = [
        { key: "active", label: "Active" },
        { key: "inactive", label: "Inactive" },
        { key: "not_relevant", label: "Not Relevant" },
    ];
    var GROUP = "members";

    var raw = JSON.parse(
        document.getElementById("timeline-data").dataset.timeline
    );
    var state = {
        years: raw.years,
        members: raw.members,
        membersById: {},
        counts: raw.message_counts,
        statuses: new Map(), // "memberId|year" -> {status, note}
    };
    state.members.forEach(function (m) {
        state.membersById[m.id] = m;
    });
    raw.statuses.forEach(function (s) {
        state.statuses.set(statusKey(s.member_id, s.year), {
            status: s.status,
            note: s.note,
        });
    });

    var sidebarEl = document.getElementById("sidebar-groups");
    var boardEl = document.getElementById("board");
    var searchEl = document.getElementById("member-search");
    var filterEl = document.getElementById("member-filter");
    var status = MS.createSaveStatus(document.getElementById("save-status"));
    var sortables = [];

    function statusKey(memberId, year) {
        return memberId + "|" + year;
    }

    function yearCount(memberId, year) {
        var byYear = state.counts[memberId];
        return (byYear && byYear[String(year)]) || 0;
    }

    // ---- Saving ------------------------------------------------------------
    var saver = MS.createSaver({
        initial: state.statuses,
        status: status,
        send: function (key, value) {
            var parts = key.split("|");
            var url = "/api/members/" + parts[0] + "/years/" + parts[1];
            return MS.fetchJson(
                url,
                value
                    ? {
                          method: "PUT",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({ status: value.status, note: value.note }),
                      }
                    : { method: "DELETE" }
            );
        },
        restore: function (key, value) {
            if (value) state.statuses.set(key, value);
            else state.statuses.delete(key);
            render();
        },
    });

    /** Apply `value` (or null to clear) at once, then save it. */
    function applyChange(memberId, year, value) {
        var key = statusKey(memberId, year);
        if (value) state.statuses.set(key, value);
        else state.statuses.delete(key);
        render();
        saver.save(key, value);
    }

    // ---- Rendering ---------------------------------------------------------
    /** Sidebar extra: a marker for each year that has a Year Status. */
    function yearMarkers(main, m) {
        var markers = el("div", "year-markers");
        state.years.forEach(function (year) {
            var s = state.statuses.get(statusKey(m.id, year));
            if (!s) return;
            var marker = el("span", "ym ym-" + s.status, String(year).slice(-2));
            marker.title = year + ": " + s.status.replace("_", " ");
            markers.appendChild(marker);
        });
        if (markers.childNodes.length) main.appendChild(markers);
    }

    function renderSidebar() {
        MS.render(sidebarEl, state.members, {
            search: searchEl,
            filter: filterEl,
            decorate: yearMarkers,
        });
    }

    function startNoteEdit(card, memberId, year) {
        var key = statusKey(memberId, year);
        var current = state.statuses.get(key);
        if (!current) return;
        var noteEl = card.querySelector(".member-note");
        var input = el("input", "note-input");
        input.type = "text";
        input.maxLength = 200;
        input.placeholder = "Status note";
        input.value = current.note || "";
        var finished = false;
        function finish(save) {
            if (finished) return;
            finished = true;
            var next = input.value.trim();
            if (save && next !== (current.note || "")) {
                applyChange(memberId, year, {
                    status: current.status,
                    note: next || null,
                });
            } else {
                render();
            }
        }
        input.addEventListener("keydown", function (e) {
            if (e.key === "Enter") {
                e.preventDefault();
                finish(true);
            } else if (e.key === "Escape") {
                e.preventDefault();
                finish(false);
            }
        });
        input.addEventListener("blur", function () {
            finish(true);
        });
        noteEl.replaceWith(input);
        input.focus();
    }

    function buildBoardCard(m, year, status) {
        var entry = state.statuses.get(statusKey(m.id, year));
        var card = el("li", "member-card status-" + status);
        card.dataset.memberId = m.id;
        card.appendChild(MS.buildAvatar(m));

        var main = el("div", "member-main");
        main.appendChild(el("div", "member-name", m.display_name));
        var n = yearCount(m.id, year);
        main.appendChild(
            el("div", "member-sub", n.toLocaleString() + (n === 1 ? " msg" : " msgs"))
        );
        var note = el("div", "member-note", entry.note || "Add a note…");
        if (entry.note) card.title = entry.note;
        else note.classList.add("note-empty");
        main.appendChild(note);
        card.appendChild(main);

        var remove = el("button", "card-remove", "×");
        remove.type = "button";
        remove.setAttribute("aria-label", "Clear " + m.display_name + " for " + year);
        remove.addEventListener("click", function (e) {
            e.stopPropagation();
            applyChange(m.id, year, null);
        });
        card.appendChild(remove);

        card.addEventListener("click", function (e) {
            if (e.target.closest(".card-remove, .note-input")) return;
            startNoteEdit(card, m.id, year);
        });
        return card;
    }

    function renderBoard() {
        boardEl.replaceChildren();
        var joined = {};
        state.members.forEach(function (m) {
            if (m.group_year !== null) {
                joined[m.group_year] = (joined[m.group_year] || 0) + 1;
            }
        });
        var perZone = {}; // "year|status" -> [members]
        state.statuses.forEach(function (s, key) {
            var parts = key.split("|");
            var m = state.membersById[parts[0]];
            if (!m) return;
            var zoneKey = parts[1] + "|" + s.status;
            (perZone[zoneKey] = perZone[zoneKey] || []).push(m);
        });

        state.years.forEach(function (year) {
            var col = el("section", "year-col");
            var h = el("h3", null, String(year) + " ");
            h.appendChild(el("span", null, "· " + (joined[year] || 0).toLocaleString() + " joined"));
            col.appendChild(h);

            STATUSES.forEach(function (st) {
                var members = (perZone[year + "|" + st.key] || []).slice();
                members.sort(function (a, b) {
                    return a.display_name.localeCompare(b.display_name);
                });
                var zone = el("div", "zone zone-" + st.key);
                var label = el("div", "zone-label");
                label.appendChild(el("span", null, st.label));
                label.appendChild(el("span", null, members.length.toLocaleString()));
                zone.appendChild(label);
                var list = el("ul", "zone-list");
                list.dataset.year = String(year);
                list.dataset.status = st.key;
                members.forEach(function (m) {
                    list.appendChild(buildBoardCard(m, year, st.key));
                });
                zone.appendChild(list);
                col.appendChild(zone);
            });
            boardEl.appendChild(col);
        });
    }

    function handleDrop(evt) {
        var memberId = evt.item.dataset.memberId;
        var to = evt.to;
        var from = evt.from;
        // Defer so Sortable finishes its own DOM work before render() replaces it.
        setTimeout(function () {
            if (to.classList.contains("sidebar-list")) {
                // Board card dropped back on the sidebar: clear that year.
                if (from.dataset.year) {
                    applyChange(memberId, Number(from.dataset.year), null);
                }
                return;
            }
            var year = Number(to.dataset.year);
            var existing = state.statuses.get(statusKey(memberId, year));
            applyChange(memberId, year, {
                status: to.dataset.status,
                note: existing ? existing.note : null,
            });
        }, 0);
    }

    function initSortables() {
        sortables.forEach(function (s) {
            s.destroy();
        });
        sortables = [];
        var common = {
            sort: false,
            delay: 150,
            delayOnTouchOnly: true,
            animation: 120,
            filter: ".card-remove, .note-input",
            preventOnFilter: false,
            onAdd: handleDrop,
        };
        document.querySelectorAll(".sidebar-list").forEach(function (list) {
            sortables.push(
                Sortable.create(
                    list,
                    Object.assign({}, common, {
                        group: {
                            name: GROUP,
                            pull: "clone",
                            put: function (to, from) {
                                // Accept only board cards (= clear).
                                return from.el.classList.contains("zone-list");
                            },
                        },
                    })
                )
            );
        });
        document.querySelectorAll(".zone-list").forEach(function (list) {
            sortables.push(
                Sortable.create(
                    list,
                    Object.assign({}, common, {
                        group: {
                            name: GROUP,
                            pull: true,
                            put: function (to, from) {
                                return (
                                    from.el.classList.contains("sidebar-list") ||
                                    from.el.dataset.year === to.el.dataset.year
                                );
                            },
                        },
                    })
                )
            );
        });
    }

    function render() {
        var boardScroll = boardEl.scrollLeft;
        var sidebarScroll = sidebarEl.scrollTop;
        renderSidebar();
        renderBoard();
        initSortables();
        boardEl.scrollLeft = boardScroll;
        sidebarEl.scrollTop = sidebarScroll;
    }

    MS.bindControls(searchEl, filterEl, render);
    MS.bindExportMenu(
        document.getElementById("export-btn"),
        document.getElementById("export-options"),
        status,
        function () {
            return "/members/export";
        },
        // Wait for pending saves so the export matches the board.
        function () {
            return saver.idleAll();
        }
    );
    render();
    // Show the newest years first on load.
    boardEl.scrollLeft = boardEl.scrollWidth;
})();
