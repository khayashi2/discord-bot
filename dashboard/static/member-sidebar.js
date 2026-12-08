/**
 * Shared pieces for the Member drag-and-drop pages (Member Timeline, Tier List):
 * the Member sidebar (search, filter, Join Date year groups), Member cards, the
 * save-status indicator, an ordered, rollback-aware saver and the Export
 * dropdown (PDF or PNG download).
 *
 * All DOM is built with createElement/textContent because names are
 * user-controlled.
 */
window.MemberSidebar = (function () {
    "use strict";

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

    /**
     * Discord avatar URLs are stored at size=1024, but cards show them at
     * 32-48px: ask the CDN for 128px, which is still sharp on 2x screens.
     */
    function avatarSrc(url) {
        try {
            var u = new URL(url);
            if (u.hostname === "cdn.discordapp.com") u.searchParams.set("size", "128");
            return u.toString();
        } catch (e) {
            return url;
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
        img.src = avatarSrc(m.avatar_url);
        img.addEventListener("error", function () {
            img.replaceWith(fallback());
        });
        return img;
    }

    /** True if Member `m` matches the search term and the filter value. */
    function matches(m, term, filter) {
        term = term.trim().toLowerCase();
        if (
            term &&
            m.display_name.toLowerCase().indexOf(term) === -1 &&
            m.username.toLowerCase().indexOf(term) === -1
        ) {
            return false;
        }
        switch (filter) {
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

    /**
     * A sidebar card: avatar, name with Left/Lurker tags, and Join Date (or
     * First Seen Date). `decorate(main, m)` may append page-specific details.
     */
    function buildCard(m, decorate) {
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
        if (decorate) decorate(main, m);

        card.appendChild(main);
        return card;
    }

    /**
     * Render `members` (already sorted by the server) into `container`, grouped
     * by Join Date year, as `ul.member-list.sidebar-list` lists.
     * options: {search, filter, decorate, emptyText}
     */
    function render(container, members, options) {
        container.replaceChildren();
        var groups = [];
        var byYear = new Map();
        members.forEach(function (m) {
            if (!matches(m, options.search.value, options.filter.value)) return;
            var g = byYear.get(m.group_year);
            if (!g) {
                g = { year: m.group_year, members: [] };
                byYear.set(m.group_year, g);
                groups.push(g);
            }
            g.members.push(m);
        });
        if (!groups.length) {
            container.appendChild(
                el("div", "tl-empty", options.emptyText || "No Members match.")
            );
            return;
        }
        groups.forEach(function (g) {
            container.appendChild(
                el("div", "group-heading", g.year === null ? "Unknown" : String(g.year))
            );
            var list = el("ul", "member-list sidebar-list");
            g.members.forEach(function (m) {
                list.appendChild(buildCard(m, options.decorate));
            });
            container.appendChild(list);
        });
    }

    /** Call `onChange` when the filter changes or (debounced) the search does. */
    function bindControls(search, filter, onChange) {
        // Debounce typing: each render rebuilds the board and its Sortables.
        var timer = null;
        search.addEventListener("input", function () {
            clearTimeout(timer);
            timer = setTimeout(onChange, 150);
        });
        filter.addEventListener("change", onChange);
    }

    /** "Saving…" / "Saved" / error text in `statusEl`, counting pending saves. */
    function createSaveStatus(statusEl) {
        var pending = 0;
        var timer = null;

        function show(text, isError) {
            clearTimeout(timer);
            statusEl.textContent = text;
            statusEl.classList.toggle("error", !!isError);
            if (isError) {
                timer = setTimeout(function () {
                    show("", false);
                }, 6000);
            }
        }

        return {
            start: function () {
                pending += 1;
                if (!statusEl.classList.contains("error")) show("Saving…", false);
            },
            /** One save settled; pass a message to report an error. */
            finish: function (errorMessage) {
                pending -= 1;
                if (errorMessage) show(errorMessage, true);
                // Don't let another save's success hide an error message.
                else if (pending === 0 && !statusEl.classList.contains("error")) {
                    show("Saved", false);
                }
            },
            error: function (message) {
                show(message, true);
            },
        };
    }

    /**
     * Optimistic, ordered saving with rollback, keyed by what is being saved
     * (a Member-year cell, a Tier List, ...).
     *
     * options.send(key, value) -> Promise that rejects on failure.
     * options.restore(key, value) puts `value` back after a failed save; value
     *   is the last one the server confirmed (undefined or null = nothing).
     * options.status: a createSaveStatus() indicator.
     *
     * Writes to one key run in order. On failure, only the newest change for
     * that key rolls back, and it rolls back to the last confirmed value, so the
     * page can't end up showing something that was never saved.
     */
    function createSaver(options) {
        var queues = new Map(); // key -> promise of the last queued write
        var latestSeq = new Map(); // key -> sequence number of the newest change
        var confirmed = new Map(options.initial || []);
        var seq = 0;

        return {
            save: function (key, value) {
                var mySeq = ++seq;
                latestSeq.set(key, mySeq);
                options.status.start();
                var chain = (queues.get(key) || Promise.resolve()).then(function () {
                    return options.send(key, value);
                });
                queues.set(key, chain.catch(function () {}));
                chain.then(
                    function () {
                        confirmed.set(key, value);
                        options.status.finish();
                    },
                    function () {
                        // A newer change to this key is still queued; it decides
                        // the outcome, so don't undo underneath it.
                        if (latestSeq.get(key) !== mySeq) {
                            options.status.finish();
                            return;
                        }
                        // Earlier writes to this key have all settled, so
                        // `confirmed` is what the server now holds.
                        options.status.finish("Couldn’t save — change undone");
                        options.restore(key, confirmed.get(key));
                    }
                );
            },
            /** Record a value just loaded from the server as confirmed. */
            confirm: function (key, value) {
                confirmed.set(key, value);
            },
            /** Promise that settles once every queued write for `key` has. */
            idle: function (key) {
                return queues.get(key) || Promise.resolve();
            },
            /** Promise that settles once every queued write (any key) has. */
            idleAll: function () {
                return Promise.all(Array.from(queues.values()));
            },
        };
    }

    /** The file name from a Content-Disposition header (filename* first). */
    function dispositionFilename(header) {
        if (!header) return null;
        var star = /filename\*=UTF-8''([^;]+)/i.exec(header);
        if (star) {
            try {
                return decodeURIComponent(star[1]);
            } catch (e) {
                // Malformed encoding: fall back to the plain filename.
            }
        }
        var plain = /filename="([^"]*)"/i.exec(header);
        return plain ? plain[1] : null;
    }

    /**
     * Export dropdown (`_export_menu.html`): picking PDF or PNG waits for
     * `ready()` (pending saves, so the file matches the board), then downloads
     * `getBaseUrl() + "." + format` under the server's file name. A null base
     * URL means there is nothing to export; failures go to `status`. Both are
     * read at pick time: a change made while "Preparing…" shows may miss it.
     */
    function bindExportMenu(button, menu, status, getBaseUrl, ready) {
        var items = Array.prototype.slice.call(menu.querySelectorAll("[data-format]"));
        var busy = false;

        function setOpen(open) {
            menu.hidden = !open;
            button.setAttribute("aria-expanded", open ? "true" : "false");
        }
        function focusItem(index) {
            items[(index + items.length) % items.length].focus();
        }

        button.addEventListener("click", function () {
            if (busy) return;
            if (menu.hidden) {
                setOpen(true);
                focusItem(0);
            } else {
                setOpen(false);
            }
        });
        button.addEventListener("keydown", function (e) {
            if (busy || button.disabled) return;
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setOpen(true);
                focusItem(e.key === "ArrowDown" ? 0 : items.length - 1);
            }
        });
        menu.addEventListener("keydown", function (e) {
            var i = items.indexOf(document.activeElement);
            if (e.key === "ArrowDown") {
                e.preventDefault();
                focusItem(i + 1);
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                focusItem(i - 1);
            } else if (e.key === "Home") {
                e.preventDefault();
                focusItem(0);
            } else if (e.key === "End") {
                e.preventDefault();
                focusItem(items.length - 1);
            } else if (e.key === "Escape") {
                e.preventDefault();
                setOpen(false);
                button.focus();
            } else if (e.key === "Tab") {
                // Leave from the button: Tab goes to what follows it,
                // Shift+Tab to what precedes it (the menu-button pattern).
                button.focus();
                setOpen(false);
            }
        });
        // Close if the page disables the button (e.g. its Tier List is gone).
        new MutationObserver(function () {
            if (button.disabled) setOpen(false);
        }).observe(button, { attributes: true, attributeFilter: ["disabled"] });
        // Close on a click anywhere else, or when focus leaves the menu.
        document.addEventListener("click", function (e) {
            if (!button.contains(e.target) && !menu.contains(e.target)) setOpen(false);
        });
        menu.addEventListener("focusout", function (e) {
            if (e.relatedTarget && !menu.contains(e.relatedTarget) && e.relatedTarget !== button) {
                setOpen(false);
            }
        });
        items.forEach(function (item) {
            item.addEventListener("click", function () {
                setOpen(false);
                button.focus();
                download(item.getAttribute("data-format"));
            });
        });

        function download(format) {
            var base = getBaseUrl();
            if (busy || !base) return;
            busy = true;
            var kind = format.toUpperCase();
            var label = button.textContent;
            button.textContent = "Preparing " + kind + "…";
            button.setAttribute("aria-busy", "true");
            Promise.resolve(ready())
                .then(function () {
                    return fetch(base + "." + format);
                })
                .then(function (resp) {
                    if (!resp.ok) throw new Error("HTTP " + resp.status);
                    var name =
                        dispositionFilename(resp.headers.get("Content-Disposition")) ||
                        "export." + format;
                    return resp.blob().then(function (blob) {
                        var link = el("a");
                        link.href = URL.createObjectURL(blob);
                        link.download = name;
                        document.body.appendChild(link);
                        link.click();
                        link.remove();
                        setTimeout(function () {
                            URL.revokeObjectURL(link.href);
                        }, 10000);
                    });
                })
                .catch(function () {
                    status.error("Couldn’t export the " + kind + ".");
                })
                .finally(function () {
                    busy = false;
                    button.textContent = label;
                    button.removeAttribute("aria-busy");
                });
        }
    }

    /** fetch() that resolves to parsed JSON (or null) and rejects on HTTP errors. */
    function fetchJson(url, options) {
        return fetch(url, options).then(function (resp) {
            if (!resp.ok) {
                return resp
                    .json()
                    .catch(function () {
                        return {};
                    })
                    .then(function (body) {
                        var err = new Error(
                            typeof body.detail === "string" ? body.detail : "HTTP " + resp.status
                        );
                        err.status = resp.status;
                        throw err;
                    });
            }
            return resp.status === 204 ? null : resp.json();
        });
    }

    return {
        el: el,
        buildAvatar: buildAvatar,
        buildCard: buildCard,
        render: render,
        bindControls: bindControls,
        createSaveStatus: createSaveStatus,
        createSaver: createSaver,
        fetchJson: fetchJson,
        bindExportMenu: bindExportMenu,
    };
})();
