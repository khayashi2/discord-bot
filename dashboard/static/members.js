/**
 * Member Timeline page.
 *
 * State-driven: the server data is parsed once into `state`; render() rebuilds
 * the sidebar and board from it. Changes are applied to state optimistically,
 * saved through the API, and rolled back if the save fails. All DOM is built
 * with createElement/textContent because names and notes are user-controlled.
 */
(function () {
    "use strict";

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
    var statusEl = document.getElementById("save-status");
    var sortables = [];

    function statusKey(memberId, year) {
        return memberId + "|" + year;
    }

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function monthYear(iso) {
        return new Date(iso).toLocaleDateString("en-US", {
            month: "short",
            year: "numeric",
            timeZone: "UTC",
        });
    }

    function yearCount(memberId, year) {
        var byYear = state.counts[memberId];
        return (byYear && byYear[String(year)]) || 0;
    }

    // ---- Save indicator ------------------------------------------------
    var pending = 0;
    var statusTimer = null;

    function setStatus(text, isError) {
        clearTimeout(statusTimer);
        statusEl.textContent = text;
        statusEl.classList.toggle("error", !!isError);
        if (isError) {
            statusTimer = setTimeout(function () {
                setStatus("", false);
            }, 6000);
        }
    }

    // ---- API -------------------------------------------------------------
    var queues = new Map(); // key -> promise, keeps writes to one cell in order
    var latestSeq = new Map(); // key -> sequence number of the newest change
    var seq = 0;
    // key -> last value the server confirmed (absent = Unplaced). Rollbacks
    // restore this, never an optimistic value that may not have been saved.
    var confirmed = new Map(state.statuses);

    function sendToApi(memberId, year, value) {
        var url = "/api/members/" + memberId + "/years/" + year;
        var options = value
            ? {
                  method: "PUT",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ status: value.status, note: value.note }),
              }
            : { method: "DELETE" };
        return fetch(url, options).then(function (resp) {
            if (!resp.ok) throw new Error("HTTP " + resp.status);
        });
    }

    /** Apply `value` (or null to clear) optimistically, save, roll back on failure. */
    function applyChange(memberId, year, value) {
        var key = statusKey(memberId, year);
        var mySeq = ++seq;
        latestSeq.set(key, mySeq);
        if (value) state.statuses.set(key, value);
        else state.statuses.delete(key);
        render();

        pending += 1;
        setStatus("Saving…", false);
        var chain = (queues.get(key) || Promise.resolve()).then(function () {
            return sendToApi(memberId, year, value);
        });
        queues.set(key, chain.catch(function () {}));
        chain
            .then(
                function () {
                    pending -= 1;
                    if (value) confirmed.set(key, value);
                    else confirmed.delete(key);
                    // Don't let another cell's success hide an undo message.
                    if (pending === 0 && !statusEl.classList.contains("error")) {
                        setStatus("Saved", false);
                    }
                },
                function () {
                    pending -= 1;
                    // A newer change to this cell is still queued; it decides
                    // what the cell ends up as, so don't undo underneath it.
                    if (latestSeq.get(key) !== mySeq) return;
                    // Writes to one cell run in order, so every earlier one has
                    // settled and `confirmed` is what the server now holds.
                    var saved = confirmed.get(key);
                    if (saved) state.statuses.set(key, saved);
                    else state.statuses.delete(key);
                    render();
                    setStatus("Couldn’t save — change undone", true);
                }
            );
    }

    // ---- Rendering ---------------------------------------------------------
    function matchesFilters(m) {
        var term = searchEl.value.trim().toLowerCase();
        if (
            term &&
            m.display_name.toLowerCase().indexOf(term) === -1 &&
            m.username.toLowerCase().indexOf(term) === -1
        ) {
            return false;
        }
        switch (filterEl.value) {
            case "current":
                return !m.departed;
            case "departed":
                return m.departed;
            case "lurkers":
                return m.lurker;
            default:
                return true;
        }
    }

    function buildAvatar(m) {
        function fallback() {
            // Array.from splits by code point, so an emoji stays whole.
            return el("div", "avatar-fallback", Array.from(m.display_name)[0] || "?");
        }
        if (!m.avatar_url) return fallback();
        var img = el("img", "avatar");
        img.alt = "";
        img.loading = "lazy";
        img.referrerPolicy = "no-referrer";
        img.src = m.avatar_url;
        img.addEventListener("error", function () {
            img.replaceWith(fallback());
        });
        return img;
    }

    function buildSidebarCard(m) {
        var card = el("li", "member-card");
        card.dataset.memberId = m.id;
        card.appendChild(buildAvatar(m));

        var main = el("div", "member-main");
        var name = el("div", "member-name", m.display_name);
        if (m.departed) name.appendChild(el("span", "tag tag-left", "Left"));
        if (m.lurker) name.appendChild(el("span", "tag tag-lurker", "Lurker"));
        main.appendChild(name);

        if (m.joined_at) {
            main.appendChild(el("div", "member-sub", "Joined " + monthYear(m.joined_at)));
        } else if (m.first_seen) {
            main.appendChild(
                el("div", "member-sub", "First seen " + monthYear(m.first_seen))
            );
        }

        var markers = el("div", "year-markers");
        state.years.forEach(function (year) {
            var s = state.statuses.get(statusKey(m.id, year));
            if (!s) return;
            var marker = el("span", "ym ym-" + s.status, String(year).slice(-2));
            marker.title = year + ": " + s.status.replace("_", " ");
            markers.appendChild(marker);
        });
        if (markers.childNodes.length) main.appendChild(markers);

        card.appendChild(main);
        return card;
    }

    function groupLabel(year) {
        return year === null ? "Unknown" : String(year);
    }

    function renderSidebar() {
        sidebarEl.replaceChildren();
        var groups = [];
        var byYear = new Map();
        state.members.forEach(function (m) {
            if (!matchesFilters(m)) return;
            var g = byYear.get(m.group_year);
            if (!g) {
                g = { year: m.group_year, members: [] };
                byYear.set(m.group_year, g);
                groups.push(g);
            }
            g.members.push(m);
        });
        if (!groups.length) {
            sidebarEl.appendChild(el("div", "tl-empty", "No Members match."));
            return;
        }
        groups.forEach(function (g) {
            sidebarEl.appendChild(el("div", "group-heading", groupLabel(g.year)));
            var list = el("ul", "member-list sidebar-list");
            g.members.forEach(function (m) {
                list.appendChild(buildSidebarCard(m));
            });
            sidebarEl.appendChild(list);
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
        card.appendChild(buildAvatar(m));

        var main = el("div", "member-main");
        main.appendChild(el("div", "member-name", m.display_name));
        var n = yearCount(m.id, year);
        main.appendChild(
            el("div", "member-sub", n.toLocaleString() + (n === 1 ? " msg" : " msgs"))
        );
        var note = el("div", "member-note", entry.note || "Add a note…");
        if (entry.note) card.title = entry.note;
        else note.style.opacity = "0.6";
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

    // Debounce typing: each render rebuilds the board and its Sortables.
    var searchTimer = null;
    searchEl.addEventListener("input", function () {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(render, 150);
    });
    filterEl.addEventListener("change", render);
    render();
    // Show the newest years first on load.
    boardEl.scrollLeft = boardEl.scrollWidth;
})();
