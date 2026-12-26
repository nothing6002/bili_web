(() => {
    "use strict";

    // ==================== Persistent Local State ====================
    const STORAGE_KEYS = {
        theme: "bilifeed.theme",
        density: "bilifeed.density",
        clickMode: "bilifeed.clickMode",
        androidOpenApp: "bilifeed.androidOpenApp",
        storyboard: "bilifeed.storyboard",
        minDurationMinutes: "bilifeed.minDurationMinutes",
        minDurationActive: "bilifeed.minDurationActive",
        minDurationExemptTags: "bilifeed.minDurationExemptTags",
        watched: "bilifeed.watched",
        watchLater: "bilifeed.watchLater",
        blockKeywords: "bilifeed.blockKeywords",
        blockUps: "bilifeed.blockUps",
        bannerDismissed: "bilifeed.bannerDismissed",
    };

    const IS_ANDROID = /Android/i.test(navigator.userAgent || "");
    const IS_TOUCH = Boolean(window.matchMedia && window.matchMedia("(hover: none), (pointer: coarse)").matches);

    const CHANNEL_LIST = ["rcmd", "discovery", "following", "popular", "toview"];

    // Client-side caches for AI summary and storyboard sprites
    const summaryCache = new Map();
    const videoshotCache = new Map();
    const videoshotInFlight = new Map();

    function loadJSON(key, fallback) {
        try {
            const raw = localStorage.getItem(key);
            return raw ? JSON.parse(raw) : fallback;
        } catch {
            return fallback;
        }
    }

    function saveJSON(key, value) {
        try {
            localStorage.setItem(key, JSON.stringify(value));
        } catch {
            // Ignore storage quota errors
        }
    }

    const state = {
        channel: "rcmd",
        rcmdBatch: null,
        batch: null,
        status: null,
        filteredVideos: [],
        focusedIndex: -1,
        isLoadingBatch: false,

        // Per-channel pagination & history state
        channels: {
            discovery: {
                track: "all",
                days: 365,
                sort: "smart",
                q: "",
                page: 1,
                history: [],
                cursor: -1,
            },
            following: {
                history: [],
                cursor: -1,
                nextOffset: "",
                hasMore: true,
            },
            popular: {
                history: [],
                cursor: -1,
                nextPn: 1,
                hasMore: true,
            },
            toview: {
                batch: null,
            },
        },

        // Filters & view options
        search: "",
        duration: localStorage.getItem(STORAGE_KEYS.minDurationActive) === "1" ? "min" : "all",
        hideWatched: false,
        highLike: false,
        sort: "default",
        density: localStorage.getItem(STORAGE_KEYS.density) || "medium",
        clickMode: localStorage.getItem(STORAGE_KEYS.clickMode) || "external",
        androidOpenApp: localStorage.getItem(STORAGE_KEYS.androidOpenApp) || "auto",
        storyboardEnabled: localStorage.getItem(STORAGE_KEYS.storyboard) !== "off",
        minDurationMinutes: (() => {
            const n = Number(localStorage.getItem(STORAGE_KEYS.minDurationMinutes));
            return Number.isFinite(n) && n > 0 ? n : 2;
        })(),
        minDurationActive: localStorage.getItem(STORAGE_KEYS.minDurationActive) === "1",
        theme: localStorage.getItem(STORAGE_KEYS.theme) || "dark",

        // User local collections
        watched: new Set(loadJSON(STORAGE_KEYS.watched, [])),
        hiddenBvids: new Set(),
        watchLater: loadJSON(STORAGE_KEYS.watchLater, []),
        blockKeywords: loadJSON(STORAGE_KEYS.blockKeywords, []),
        blockUps: loadJSON(STORAGE_KEYS.blockUps, []), // [{mid, name}]
        minDurationExemptTags: loadJSON(STORAGE_KEYS.minDurationExemptTags, []),
        lastExemptCount: 0,
        bannerDismissed: sessionStorage.getItem(STORAGE_KEYS.bannerDismissed) === "1",

        // Active preview & summary context
        previewIndex: -1,
        previewVideo: null,
        summaryVideo: null,
        lastAuthLogin: null,

        // QR login polling & remote SSE
        qrKey: "",
        qrTimer: null,
        statusTimer: null,
        initTimer: null,
        isLoadingInitial: false,
        initRetryCount: 0,
        prefetchedNext: null,
        isPrefetchingNext: false,
        syncTimer: null,
        pendingSyncPatch: {},
        remoteES: null,
        remoteStateTimer: null,
        lastRemoteStateKey: "",
        remoteCount: 0,
    };

    // ==================== DOM References ====================
    const $ = (id) => document.getElementById(id);

    const els = {
        batchMeta: $("batchMeta"),
        preloadPill: $("preloadPill"),
        preloadDot: $("preloadDot"),
        preloadText: $("preloadText"),
        authPill: $("authPill"),
        authAvatar: $("authAvatar"),
        authDot: $("authDot"),
        authText: $("authText"),
        prevBatchBtn: $("prevBatchBtn"),
        nextBatchBtn: $("nextBatchBtn"),
        nextBatchLabel: $("nextBatchLabel"),
        bottomPrevBtn: $("bottomPrevBtn"),
        bottomNextBtn: $("bottomNextBtn"),
        bottomNextText: $("bottomNextText"),
        scrollTopBtn: $("scrollTopBtn"),

        watchLaterBtn: $("watchLaterBtn"),
        watchLaterBadge: $("watchLaterBadge"),
        settingsBtn: $("settingsBtn"),
        remoteBtn: $("remoteBtn"),
        remoteBadge: $("remoteBadge"),
        remoteModal: $("remoteModal"),
        remoteQrBox: $("remoteQrBox"),
        remoteUrlText: $("remoteUrlText"),
        remoteStatusText: $("remoteStatusText"),
        helpBtn: $("helpBtn"),
        themeBtn: $("themeBtn"),
        themeColorMeta: $("themeColorMeta"),
        filterToolbar: $("filterToolbar"),

        mobileDock: $("mobileDock"),
        mobilePrevBtn: $("mobilePrevBtn"),
        mobileFilterBtn: $("mobileFilterBtn"),
        mobileFilterDot: $("mobileFilterDot"),
        mobileNextBtn: $("mobileNextBtn"),
        mobileNextLabel: $("mobileNextLabel"),
        mobileWatchLaterBtn: $("mobileWatchLaterBtn"),
        mobileWatchLaterBadge: $("mobileWatchLaterBadge"),
        mobileSettingsBtn: $("mobileSettingsBtn"),

        // Channel switcher & Discovery bar
        channelTabs: $("channelTabs"),
        discoveryBar: $("discoveryBar"),
        discoveryTrackControl: $("discoveryTrackControl"),
        discoveryDaysSelect: $("discoveryDaysSelect"),
        discoverySortSelect: $("discoverySortSelect"),
        discoveryQueryInput: $("discoveryQueryInput"),
        discoveryQueryBtn: $("discoveryQueryBtn"),
        discoveryQueryClearBtn: $("discoveryQueryClearBtn"),
        discoveryTopics: $("discoveryTopics"),

        searchInput: $("searchInput"),
        searchClearBtn: $("searchClearBtn"),
        durationFilter: $("durationFilter"),
        minDurationBtn: $("minDurationBtn"),
        minDurationInput: $("minDurationInput"),
        hideWatchedChip: $("hideWatchedChip"),
        highLikeChip: $("highLikeChip"),
        sortSelect: $("sortSelect"),
        densityControl: $("densityControl"),

        authBanner: $("authBanner"),
        authBannerText: $("authBannerText"),
        bannerQrBtn: $("bannerQrBtn"),
        bannerCookieBtn: $("bannerCookieBtn"),
        bannerCloseBtn: $("bannerCloseBtn"),
        errorBanner: $("errorBanner"),
        errorBannerText: $("errorBannerText"),
        errorRetryBtn: $("errorRetryBtn"),
        filterSummary: $("filterSummary"),
        filterSummaryText: $("filterSummaryText"),
        resetFiltersBtn: $("resetFiltersBtn"),

        videoGrid: $("videoGrid"),
        emptyState: $("emptyState"),
        emptyTitle: $("emptyTitle"),
        emptySubtitle: $("emptySubtitle"),
        emptyResetBtn: $("emptyResetBtn"),
        emptyNextBtn: $("emptyNextBtn"),

        // Preview modal
        previewModal: $("previewModal"),
        previewTitle: $("previewTitle"),
        previewSub: $("previewSub"),
        previewOpenBili: $("previewOpenBili"),
        previewSummaryBtn: $("previewSummaryBtn"),
        previewWatchLaterBtn: $("previewWatchLaterBtn"),
        previewIframe: $("previewIframe"),
        previewPrevBtn: $("previewPrevBtn"),
        previewNextBtn: $("previewNextBtn"),

        // AI Summary modal
        summaryModal: $("summaryModal"),
        summaryModalTitle: $("summaryModalTitle"),
        summaryModalSub: $("summaryModalSub"),
        summaryPreviewBtn: $("summaryPreviewBtn"),
        summaryOpenBili: $("summaryOpenBili"),
        summaryModalBody: $("summaryModalBody"),

        // Auth modal
        authModal: $("authModal"),
        modalAuthAvatar: $("modalAuthAvatar"),
        modalAuthName: $("modalAuthName"),
        modalAuthDesc: $("modalAuthDesc"),
        recheckAuthBtn: $("recheckAuthBtn"),
        refreshBadge: $("refreshBadge"),
        refreshSummary: $("refreshSummary"),
        refreshMeta: $("refreshMeta"),
        manualRefreshCheckBtn: $("manualRefreshCheckBtn"),
        authTabQr: $("authTabQr"),
        authTabCookie: $("authTabCookie"),
        qrBox: $("qrBox"),
        qrStatus: $("qrStatus"),
        refreshQrBtn: $("refreshQrBtn"),
        cookieInput: $("cookieInput"),
        refreshTokenInput: $("refreshTokenInput"),
        saveCookieBtn: $("saveCookieBtn"),

        // Settings modal
        settingsModal: $("settingsModal"),
        pagesPerBatchSelect: $("pagesPerBatchSelect"),
        clickModeSelect: $("clickModeSelect"),
        androidAppOpenSelect: $("androidAppOpenSelect"),
        storyboardSelect: $("storyboardSelect"),
        settingsMinDurationToggle: $("settingsMinDurationToggle"),
        settingsMinDurationInput: $("settingsMinDurationInput"),
        exemptTagInput: $("exemptTagInput"),
        addExemptTagBtn: $("addExemptTagBtn"),
        exemptTagList: $("exemptTagList"),
        blockKeywordInput: $("blockKeywordInput"),
        addBlockKeywordBtn: $("addBlockKeywordBtn"),
        blockKeywordList: $("blockKeywordList"),
        blockUpList: $("blockUpList"),
        cacheStatsText: $("cacheStatsText"),
        clearWatchedBtn: $("clearWatchedBtn"),
        resetSeenBtn: $("resetSeenBtn"),

        // Help modal
        helpModal: $("helpModal"),

        // Drawer
        watchLaterBackdrop: $("watchLaterBackdrop"),
        watchLaterDrawer: $("watchLaterDrawer"),
        drawerCount: $("drawerCount"),
        watchLaterList: $("watchLaterList"),
        clearWatchLaterBtn: $("clearWatchLaterBtn"),
        closeDrawerBtn: $("closeDrawerBtn"),

        toastContainer: $("toastContainer"),
    };

    // ==================== Formatting Helpers ====================
    function formatCount(num) {
        const n = Number(num) || 0;
        if (n >= 100000000) return (n / 100000000).toFixed(1) + "亿";
        if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, "") + "万";
        return String(n);
    }

    function formatRelativeTime(unixSec) {
        if (!unixSec) return "";
        const now = Math.floor(Date.now() / 1000);
        const diff = now - unixSec;
        if (diff < 60) return "刚刚";
        if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`;
        if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`;
        if (diff < 86400 * 15) return `${Math.floor(diff / 86400)}天前`;
        const d = new Date(unixSec * 1000);
        const y = d.getFullYear();
        const m = String(d.getMonth() + 1).padStart(2, "0");
        const day = String(d.getDate()).padStart(2, "0");
        return y === new Date().getFullYear() ? `${m}-${day}` : `${y}-${m}-${day}`;
    }

    function formatSeconds(sec) {
        const total = Math.max(0, Math.floor(Number(sec) || 0));
        const h = Math.floor(total / 3600);
        const m = Math.floor((total % 3600) / 60);
        const s = total % 60;
        const pad = (n) => String(n).padStart(2, "0");
        return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
    }

    function formatDateTime(unixSec) {
        if (!unixSec) return "";
        const d = new Date(unixSec * 1000);
        const pad = (n) => String(n).padStart(2, "0");
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }

    function showToast(message, type = "info", action = null) {
        const toast = document.createElement("div");
        toast.className = `toast ${type}`;
        const span = document.createElement("span");
        span.textContent = message;
        toast.appendChild(span);

        if (action && action.label && action.onClick) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "link-btn";
            btn.textContent = action.label;
            btn.addEventListener("click", () => {
                action.onClick();
                toast.remove();
            });
            toast.appendChild(btn);
        }

        els.toastContainer.appendChild(toast);
        setTimeout(() => {
            toast.style.opacity = "0";
            toast.style.transition = "opacity 0.25s";
            setTimeout(() => toast.remove(), 260);
        }, action ? 4500 : 2800);
    }

    async function apiFetch(url, options = {}) {
        const resp = await fetch(url, {
            headers: { "Content-Type": "application/json", ...(options.headers || {}) },
            ...options,
        });
        const data = await resp.json().catch(() => ({}));
        return { ok: resp.ok, status: resp.status, data };
    }

    // ==================== Cross-Browser Local User Data Sync ====================
    function scheduleUserDataSync(patch) {
        if (!patch || typeof patch !== "object") return;
        Object.assign(state.pendingSyncPatch, patch);
        clearTimeout(state.syncTimer);
        state.syncTimer = setTimeout(async () => {
            const payload = state.pendingSyncPatch;
            state.pendingSyncPatch = {};
            try {
                await apiFetch("/api/user-data", {
                    method: "POST",
                    body: JSON.stringify({ data: payload, merge: false }),
                });
            } catch {
                // LocalStorage still holds the state; next sync will persist
            }
        }, 250);
    }

    function currentPrefsSnapshot() {
        return {
            theme: state.theme,
            density: state.density,
            clickMode: state.clickMode,
            androidOpenApp: state.androidOpenApp,
            storyboardEnabled: state.storyboardEnabled,
            minDurationMinutes: state.minDurationMinutes,
            minDurationActive: state.minDurationActive,
        };
    }

    async function hydrateUserDataFromServer() {
        try {
            const { ok, data } = await apiFetch("/api/user-data");
            if (!ok || !data.ok || !data.data) return;
            const remote = data.data;

            const hasLocalData =
                state.watched.size > 0 ||
                state.watchLater.length > 0 ||
                state.blockKeywords.length > 0 ||
                state.blockUps.length > 0 ||
                state.minDurationExemptTags.length > 0 ||
                state.minDurationActive;

            if (!remote.updated_at && hasLocalData) {
                // First migration: upload existing browser localStorage data to user_data.json
                await apiFetch("/api/user-data", {
                    method: "POST",
                    body: JSON.stringify({
                        merge: true,
                        data: {
                            watched: Array.from(state.watched),
                            watchLater: state.watchLater,
                            blockKeywords: state.blockKeywords,
                            blockUps: state.blockUps,
                            minDurationExemptTags: state.minDurationExemptTags,
                            prefs: currentPrefsSnapshot(),
                        },
                    }),
                });
                return;
            }

            if (remote.updated_at) {
                if (Array.isArray(remote.watched)) {
                    state.watched = new Set(remote.watched);
                    saveJSON(STORAGE_KEYS.watched, remote.watched);
                }
                if (Array.isArray(remote.watchLater)) {
                    state.watchLater = remote.watchLater;
                    saveJSON(STORAGE_KEYS.watchLater, remote.watchLater);
                }
                if (Array.isArray(remote.blockKeywords)) {
                    state.blockKeywords = remote.blockKeywords;
                    saveJSON(STORAGE_KEYS.blockKeywords, remote.blockKeywords);
                }
                if (Array.isArray(remote.blockUps)) {
                    state.blockUps = remote.blockUps;
                    saveJSON(STORAGE_KEYS.blockUps, remote.blockUps);
                }
                if (Array.isArray(remote.minDurationExemptTags)) {
                    state.minDurationExemptTags = remote.minDurationExemptTags;
                    saveJSON(STORAGE_KEYS.minDurationExemptTags, remote.minDurationExemptTags);
                }
                if (remote.prefs && typeof remote.prefs === "object") {
                    if (remote.prefs.theme) applyTheme(remote.prefs.theme, false);
                    if (remote.prefs.density) applyDensity(remote.prefs.density, false);
                    if (remote.prefs.clickMode) {
                        state.clickMode = remote.prefs.clickMode;
                        localStorage.setItem(STORAGE_KEYS.clickMode, state.clickMode);
                    }
                    if (remote.prefs.androidOpenApp) {
                        state.androidOpenApp = remote.prefs.androidOpenApp;
                        localStorage.setItem(STORAGE_KEYS.androidOpenApp, state.androidOpenApp);
                    }
                    if (typeof remote.prefs.storyboardEnabled === "boolean") {
                        state.storyboardEnabled = remote.prefs.storyboardEnabled;
                        localStorage.setItem(STORAGE_KEYS.storyboard, state.storyboardEnabled ? "on" : "off");
                    }
                    if (typeof remote.prefs.minDurationMinutes === "number" && remote.prefs.minDurationMinutes > 0) {
                        state.minDurationMinutes = remote.prefs.minDurationMinutes;
                        localStorage.setItem(STORAGE_KEYS.minDurationMinutes, String(state.minDurationMinutes));
                    }
                    if (typeof remote.prefs.minDurationActive === "boolean") {
                        state.minDurationActive = remote.prefs.minDurationActive;
                        localStorage.setItem(STORAGE_KEYS.minDurationActive, state.minDurationActive ? "1" : "0");
                        if (state.minDurationActive) {
                            state.duration = "min";
                        } else if (state.duration === "min") {
                            state.duration = "all";
                        }
                    }
                }
                updateWatchLaterUI();
                renderBlocklists();
                renderExemptTags();
                syncMinDurationControls();
                updateCacheStats();
                if (state.batch) renderGrid(false);
            }
        } catch {
            // Silently fall back to browser localStorage
        }
    }

    // ==================== Theme & Density ====================
    function applyTheme(theme, sync = true) {
        state.theme = theme === "light" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", state.theme);
        localStorage.setItem(STORAGE_KEYS.theme, state.theme);
        if (els.themeColorMeta) {
            els.themeColorMeta.setAttribute("content", state.theme === "light" ? "#f3f5f8" : "#0e1015");
        }
        els.themeBtn.textContent = state.theme === "dark" ? "☀️" : "🌙";
        els.themeBtn.title = state.theme === "dark" ? "切换到浅色主题" : "切换到深色主题";
        if (sync) scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
    }

    function applyDensity(density, sync = true) {
        if (!["large", "medium", "compact"].includes(density)) density = "medium";
        state.density = density;
        localStorage.setItem(STORAGE_KEYS.density, density);
        els.videoGrid.className = `video-grid density-${density}`;
        els.densityControl.querySelectorAll(".seg-btn").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.density === density);
        });
        if (sync) scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
    }

    // ==================== Watched & Watch Later ====================
    function markWatched(bvid) {
        if (!bvid) return;
        state.watched.add(bvid);
        // Keep bounded at last 1500 watched videos
        const arr = Array.from(state.watched);
        if (arr.length > 1500) {
            state.watched = new Set(arr.slice(arr.length - 1500));
        }
        saveJSON(STORAGE_KEYS.watched, Array.from(state.watched));
        scheduleUserDataSync({ watched: Array.from(state.watched) });
        const card = els.videoGrid.querySelector(`[data-bvid="${CSS.escape(bvid)}"]`);
        if (card) {
            card.classList.add("watched");
            const topLeft = card.querySelector(".thumb-top-left");
            if (topLeft && !topLeft.querySelector(".watched-tag")) {
                const tag = document.createElement("span");
                tag.className = "pill-tag watched-tag";
                tag.textContent = "已看";
                topLeft.appendChild(tag);
            }
        }
        updateCacheStats();
    }

    function isWatchLater(bvid) {
        return state.watchLater.some((v) => v.bvid === bvid);
    }

    function toggleWatchLater(video) {
        if (!video || !video.bvid) return;
        const idx = state.watchLater.findIndex((v) => v.bvid === video.bvid);
        if (idx >= 0) {
            state.watchLater.splice(idx, 1);
            showToast("已从「稍后再看」移除", "info");
        } else {
            state.watchLater.unshift({
                bvid: video.bvid,
                title: video.title,
                uri: video.uri,
                pic_thumb: video.pic_thumb || video.pic,
                duration_str: video.duration_str,
                owner_name: video.owner?.name || "",
                saved_at: Date.now(),
            });
            showToast("已加入「稍后再看」", "success");
        }
        saveJSON(STORAGE_KEYS.watchLater, state.watchLater);
        scheduleUserDataSync({ watchLater: state.watchLater });
        updateWatchLaterUI();
        renderGrid(false);
        if (state.previewIndex >= 0) updatePreviewWatchLaterBtn();
    }

    function updateWatchLaterUI() {
        const count = state.watchLater.length;
        els.watchLaterBadge.textContent = String(count);
        els.watchLaterBadge.classList.toggle("hidden", count === 0);
        if (els.mobileWatchLaterBadge) {
            els.mobileWatchLaterBadge.textContent = String(count);
            els.mobileWatchLaterBadge.classList.toggle("hidden", count === 0);
        }
        els.drawerCount.textContent = String(count);

        els.watchLaterList.innerHTML = "";
        if (count === 0) {
            const empty = document.createElement("div");
            empty.className = "empty-state";
            empty.style.padding = "48px 16px";
            empty.textContent = "还没有保存视频。在卡片上点击 📌 或按 S 键即可加入。";
            els.watchLaterList.appendChild(empty);
            return;
        }

        const isLoggedIn = Boolean(state.status?.auth?.is_login);
        state.watchLater.forEach((item) => {
            const row = document.createElement("div");
            row.className = "wl-item";

            const img = document.createElement("img");
            img.className = "wl-thumb";
            img.src = item.pic_thumb;
            img.alt = item.title;
            img.loading = "lazy";
            img.referrerPolicy = "no-referrer";

            const info = document.createElement("div");
            info.className = "wl-info";

            const title = document.createElement("a");
            title.className = "wl-title";
            title.href = item.uri;
            title.target = "_blank";
            title.rel = "noopener noreferrer";
            title.textContent = item.title;
            title.addEventListener("click", (e) => {
                if (IS_ANDROID && state.androidOpenApp !== "off") {
                    e.preventDefault();
                    openVideoExternal({ bvid: item.bvid, uri: item.uri });
                } else {
                    markWatched(item.bvid);
                }
            });

            const meta = document.createElement("div");
            meta.className = "wl-meta";
            meta.textContent = `${item.owner_name || "UP主"} · ${item.duration_str || ""}`;

            const actions = document.createElement("div");
            actions.className = "wl-actions";

            const openBtn = document.createElement("button");
            openBtn.type = "button";
            openBtn.className = "btn btn-xs btn-ghost";
            openBtn.textContent = "打开";
            openBtn.addEventListener("click", () => {
                openVideoExternal({ bvid: item.bvid, uri: item.uri });
            });

            const previewBtn = document.createElement("button");
            previewBtn.type = "button";
            previewBtn.className = "btn btn-xs btn-ghost";
            previewBtn.textContent = "预览";
            previewBtn.addEventListener("click", () => {
                closeDrawer();
                openPreviewByVideo({
                    bvid: item.bvid,
                    title: item.title,
                    uri: item.uri,
                    pic_thumb: item.pic_thumb,
                    duration_str: item.duration_str,
                    owner: { name: item.owner_name },
                    stat: {},
                });
            });

            actions.append(openBtn, previewBtn);

            if (isLoggedIn) {
                const syncBtn = document.createElement("button");
                syncBtn.type = "button";
                syncBtn.className = "btn btn-xs btn-primary";
                syncBtn.textContent = "同步B站";
                syncBtn.addEventListener("click", () => syncToBiliWatchLater(item.bvid, syncBtn));
                actions.appendChild(syncBtn);
            }

            const rmBtn = document.createElement("button");
            rmBtn.type = "button";
            rmBtn.className = "btn btn-xs btn-ghost";
            rmBtn.textContent = "移除";
            rmBtn.addEventListener("click", () => {
                state.watchLater = state.watchLater.filter((x) => x.bvid !== item.bvid);
                saveJSON(STORAGE_KEYS.watchLater, state.watchLater);
                scheduleUserDataSync({ watchLater: state.watchLater });
                updateWatchLaterUI();
                renderGrid(false);
            });
            actions.appendChild(rmBtn);

            info.append(title, meta, actions);
            row.append(img, info);
            els.watchLaterList.appendChild(row);
        });
    }

    async function syncToBiliWatchLater(bvid, btnEl) {
        if (btnEl) {
            btnEl.disabled = true;
            btnEl.textContent = "同步中...";
        }
        try {
            const { ok, data } = await apiFetch("/api/watch-later/sync", {
                method: "POST",
                body: JSON.stringify({ bvid }),
            });
            if (ok && data.ok) {
                showToast("已同步到 B 站官方「稍后再看」", "success");
                if (btnEl) btnEl.textContent = "已同步 ✓";
            } else {
                showToast(data.error || "同步失败", "error");
                if (btnEl) {
                    btnEl.disabled = false;
                    btnEl.textContent = "同步B站";
                }
            }
        } catch {
            showToast("网络错误，同步失败", "error");
            if (btnEl) {
                btnEl.disabled = false;
                btnEl.textContent = "同步B站";
            }
        }
    }

    // ==================== Blocklist ====================
    function isBlocked(video) {
        if (!video) return true;
        if (state.hiddenBvids.has(video.bvid)) return true;

        const upMid = video.owner?.mid;
        const upName = (video.owner?.name || "").toLowerCase();
        if (
            state.blockUps.some(
                (u) => (upMid && u.mid && u.mid === upMid) || (u.name && u.name.toLowerCase() === upName)
            )
        ) {
            return true;
        }

        const titleLower = (video.title || "").toLowerCase();
        if (state.blockKeywords.some((kw) => kw && titleLower.includes(kw.toLowerCase()))) {
            return true;
        }
        return false;
    }

    function blockUp(owner) {
        if (!owner || !owner.name) return;
        const exists = state.blockUps.some(
            (u) => (owner.mid && u.mid === owner.mid) || u.name === owner.name
        );
        if (!exists) {
            state.blockUps.push({ mid: owner.mid || 0, name: owner.name });
            saveJSON(STORAGE_KEYS.blockUps, state.blockUps);
            scheduleUserDataSync({ blockUps: state.blockUps });
        }
        renderBlocklists();
        renderGrid(false);
        showToast(`已屏蔽 UP 主：${owner.name}`, "info", {
            label: "撤销",
            onClick: () => {
                state.blockUps = state.blockUps.filter(
                    (u) => !((owner.mid && u.mid === owner.mid) || u.name === owner.name)
                );
                saveJSON(STORAGE_KEYS.blockUps, state.blockUps);
                scheduleUserDataSync({ blockUps: state.blockUps });
                renderBlocklists();
                renderGrid(false);
            },
        });
    }

    function hideVideo(video) {
        if (!video) return;
        state.hiddenBvids.add(video.bvid);
        renderGrid(false);
        showToast("已隐藏该视频", "info", {
            label: "屏蔽该 UP 主",
            onClick: () => blockUp(video.owner),
        });
    }

    function renderBlocklists() {
        els.blockKeywordList.innerHTML = "";
        if (state.blockKeywords.length === 0) {
            const hint = document.createElement("span");
            hint.className = "muted-hint";
            hint.textContent = "暂无屏蔽关键词";
            els.blockKeywordList.appendChild(hint);
        } else {
            state.blockKeywords.forEach((kw) => {
                const chip = document.createElement("span");
                chip.className = "tag-chip";
                const text = document.createElement("span");
                text.textContent = kw;
                const btn = document.createElement("button");
                btn.type = "button";
                btn.textContent = "✕";
                btn.addEventListener("click", () => {
                    state.blockKeywords = state.blockKeywords.filter((k) => k !== kw);
                    saveJSON(STORAGE_KEYS.blockKeywords, state.blockKeywords);
                    scheduleUserDataSync({ blockKeywords: state.blockKeywords });
                    renderBlocklists();
                    renderGrid(false);
                });
                chip.append(text, btn);
                els.blockKeywordList.appendChild(chip);
            });
        }

        els.blockUpList.innerHTML = "";
        if (state.blockUps.length === 0) {
            const hint = document.createElement("span");
            hint.className = "muted-hint";
            hint.textContent = "暂无屏蔽 UP 主";
            els.blockUpList.appendChild(hint);
        } else {
            state.blockUps.forEach((up) => {
                const chip = document.createElement("span");
                chip.className = "tag-chip";
                const text = document.createElement("span");
                text.textContent = up.name;
                const btn = document.createElement("button");
                btn.type = "button";
                btn.textContent = "✕";
                btn.addEventListener("click", () => {
                    state.blockUps = state.blockUps.filter((u) => u !== up);
                    saveJSON(STORAGE_KEYS.blockUps, state.blockUps);
                    scheduleUserDataSync({ blockUps: state.blockUps });
                    renderBlocklists();
                    renderGrid(false);
                });
                chip.append(text, btn);
                els.blockUpList.appendChild(chip);
            });
        }
    }

    function isExemptFromMinDuration(video) {
        if (!video || !state.minDurationExemptTags.length) return false;
        const haystack = [
            video.title,
            video.tag,
            video.typename,
            video.rcmd_reason,
            video.topic_label,
            video.owner?.name,
        ]
            .filter(Boolean)
            .join(" ")
            .toLowerCase();
        return state.minDurationExemptTags.some((tag) => tag && haystack.includes(tag.toLowerCase()));
    }

    function renderExemptTags() {
        if (!els.exemptTagList) return;
        els.exemptTagList.innerHTML = "";
        if (state.minDurationExemptTags.length === 0) {
            const hint = document.createElement("span");
            hint.className = "muted-hint";
            hint.textContent = "暂无豁免标签（启用最小时长后，所有低于该时长的视频都会被隐藏）";
            els.exemptTagList.appendChild(hint);
            return;
        }
        state.minDurationExemptTags.forEach((tag) => {
            const chip = document.createElement("span");
            chip.className = "tag-chip";
            const text = document.createElement("span");
            text.textContent = tag;
            const btn = document.createElement("button");
            btn.type = "button";
            btn.textContent = "✕";
            btn.addEventListener("click", () => {
                state.minDurationExemptTags = state.minDurationExemptTags.filter((t) => t !== tag);
                saveJSON(STORAGE_KEYS.minDurationExemptTags, state.minDurationExemptTags);
                scheduleUserDataSync({ minDurationExemptTags: state.minDurationExemptTags });
                renderExemptTags();
                renderGrid(false);
            });
            chip.append(text, btn);
            els.exemptTagList.appendChild(chip);
        });
    }

    // ==================== Filtering, Sorting & Rendering ====================
    function computeFilteredVideos() {
        const raw = state.batch?.videos || [];
        const kw = state.search.trim().toLowerCase();
        state.lastExemptCount = 0;

        let list = raw.filter((v) => {
            if (isBlocked(v)) return false;
            if (state.hideWatched && state.watched.has(v.bvid)) return false;
            if (state.highLike && (v.stat?.like || 0) < 5000) return false;

            const dur = Number(v.duration) || 0;
            if (state.duration === "short" && dur >= 300) return false;
            if (state.duration === "medium" && (dur < 300 || dur > 1200)) return false;
            if (state.duration === "long" && dur <= 1200) return false;
            if (state.duration === "min") {
                const minSec = Math.max(0, Number(state.minDurationMinutes) || 0) * 60;
                if (dur <= minSec) {
                    if (isExemptFromMinDuration(v)) {
                        state.lastExemptCount += 1;
                    } else {
                        return false;
                    }
                }
            }

            if (kw) {
                const haystack = `${v.title} ${v.owner?.name || ""}`.toLowerCase();
                if (!haystack.includes(kw)) return false;
            }
            return true;
        });

        const sortBy = state.sort;
        if (sortBy !== "default") {
            list = list.slice();
            if (sortBy === "view") list.sort((a, b) => (b.stat?.view || 0) - (a.stat?.view || 0));
            else if (sortBy === "like") list.sort((a, b) => (b.stat?.like || 0) - (a.stat?.like || 0));
            else if (sortBy === "danmaku") list.sort((a, b) => (b.stat?.danmaku || 0) - (a.stat?.danmaku || 0));
            else if (sortBy === "duration_desc") list.sort((a, b) => (b.duration || 0) - (a.duration || 0));
            else if (sortBy === "duration_asc") list.sort((a, b) => (a.duration || 0) - (b.duration || 0));
            else if (sortBy === "newest") list.sort((a, b) => (b.pubdate || 0) - (a.pubdate || 0));
        }

        state.filteredVideos = list;
        return list;
    }

    function renderSkeletons(count = 12) {
        els.emptyState.classList.add("hidden");
        els.videoGrid.innerHTML = "";
        const frag = document.createDocumentFragment();
        for (let i = 0; i < count; i++) {
            const sk = document.createElement("div");
            sk.className = "skeleton-card";
            sk.innerHTML =
                '<div class="skeleton-thumb"></div>' +
                '<div class="skeleton-body"><div class="skeleton-line"></div><div class="skeleton-line short"></div></div>';
            frag.appendChild(sk);
        }
        els.videoGrid.appendChild(frag);
    }

    function buildVideoCard(video, index) {
        const watched = state.watched.has(video.bvid);
        const saved = isWatchLater(video.bvid);

        const card = document.createElement("article");
        card.className = "video-card" + (watched ? " watched" : "");
        card.dataset.bvid = video.bvid;
        card.dataset.index = String(index);
        card.setAttribute("role", "button");
        card.setAttribute("tabindex", index === 0 ? "0" : "-1");
        card.setAttribute("aria-label", `视频: ${video.title}`);

        // Thumbnail wrapper
        const thumbWrap = document.createElement("div");
        thumbWrap.className = "thumb-wrap";

        const img = document.createElement("img");
        img.className = "thumb-img";
        img.src = video.pic_thumb || video.pic;
        img.alt = video.title;
        img.loading = "lazy";
        img.decoding = "async";
        img.referrerPolicy = "no-referrer";
        img.addEventListener(
            "error",
            () => {
                if (video.pic && img.src !== video.pic) img.src = video.pic;
            },
            { once: true }
        );

        // Top-left tags
        const topLeft = document.createElement("div");
        topLeft.className = "thumb-top-left";
        if (video.topic_label) {
            const tTag = document.createElement("span");
            tTag.className = "pill-tag topic-tag";
            tTag.textContent = video.topic_label;
            topLeft.appendChild(tTag);
        } else if (video.is_followed) {
            const fTag = document.createElement("span");
            fTag.className = "pill-tag followed";
            fTag.textContent = "已关注";
            topLeft.appendChild(fTag);
        } else if (video.rcmd_reason) {
            const rTag = document.createElement("span");
            rTag.className = "pill-tag reason";
            rTag.textContent = video.rcmd_reason;
            topLeft.appendChild(rTag);
        }
        if (watched) {
            const wTag = document.createElement("span");
            wTag.className = "pill-tag watched-tag";
            wTag.textContent = "已看";
            topLeft.appendChild(wTag);
        }

        // Top-right quick actions
        const actions = document.createElement("div");
        actions.className = "thumb-actions" + (saved ? " has-active" : "");

        const aiBtn = document.createElement("button");
        aiBtn.type = "button";
        aiBtn.className = "card-action-btn";
        aiBtn.title = "AI 视频摘要速览 (I)";
        aiBtn.textContent = "✨";
        aiBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            openSummaryModal(video);
        });

        const previewBtn = document.createElement("button");
        previewBtn.type = "button";
        previewBtn.className = "card-action-btn";
        previewBtn.title = "站内弹窗预览 (Space / P)";
        previewBtn.textContent = "▶";
        previewBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            openPreviewAt(index);
        });

        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "card-action-btn" + (saved ? " saved" : "");
        saveBtn.title = saved ? "移出稍后再看 (S)" : "加入稍后再看 (S)";
        saveBtn.textContent = "📌";
        saveBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            toggleWatchLater(video);
        });

        const hideBtn = document.createElement("button");
        hideBtn.type = "button";
        hideBtn.className = "card-action-btn danger";
        if (state.channel === "toview" && video.is_toview) {
            hideBtn.title = "从 B 站官方稍后再看移除";
            hideBtn.textContent = "🗑";
            hideBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                removeFromOfficialToview(video);
            });
        } else {
            hideBtn.title = "隐藏此视频 / 屏蔽 UP (X)";
            hideBtn.textContent = "✕";
            hideBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                hideVideo(video);
            });
        }

        actions.append(aiBtn, previewBtn, saveBtn, hideBtn);

        // Storyboard hover scrub layer
        const sbLayer = document.createElement("div");
        sbLayer.className = "storyboard-layer";
        const sbProgress = document.createElement("div");
        sbProgress.className = "storyboard-progress";
        const sbFill = document.createElement("div");
        sbFill.className = "storyboard-progress-fill";
        sbProgress.appendChild(sbFill);
        const sbTime = document.createElement("div");
        sbTime.className = "storyboard-time";

        // Bottom stats & duration
        const thumbBottom = document.createElement("div");
        thumbBottom.className = "thumb-bottom";

        const statRow = document.createElement("div");
        statRow.className = "stat-row";

        const viewEl = document.createElement("span");
        viewEl.className = "stat-item";
        viewEl.textContent = `▷ ${formatCount(video.stat?.view)}`;

        statRow.appendChild(viewEl);
        if (video.stat?.favorite) {
            const favEl = document.createElement("span");
            favEl.className = "stat-item";
            favEl.textContent = `★ ${formatCount(video.stat.favorite)}`;
            statRow.appendChild(favEl);
        } else {
            const dmEl = document.createElement("span");
            dmEl.className = "stat-item";
            dmEl.textContent = `💬 ${formatCount(video.stat?.danmaku)}`;
            statRow.appendChild(dmEl);
        }

        const durEl = document.createElement("span");
        durEl.className = "duration-badge";
        durEl.textContent = video.duration_str || "00:00";

        thumbBottom.append(statRow, durEl);
        thumbWrap.append(img, sbLayer, sbProgress, sbTime, topLeft, actions, thumbBottom);

        // Attach hover storyboard scrubber
        attachStoryboard(thumbWrap, sbLayer, sbFill, sbTime, video);

        // Body
        const body = document.createElement("div");
        body.className = "card-body";

        const titleEl = document.createElement("h3");
        titleEl.className = "card-title";
        titleEl.title = video.title;

        const titleLink = document.createElement("a");
        titleLink.href = video.uri;
        titleLink.target = "_blank";
        titleLink.rel = "noopener noreferrer";
        titleLink.textContent = video.title;
        titleLink.tabIndex = -1;
        titleLink.addEventListener("click", (e) => {
            e.stopPropagation();
            if (state.clickMode === "preview") {
                e.preventDefault();
                openPreviewAt(index);
            } else if (IS_ANDROID && state.androidOpenApp !== "off") {
                e.preventDefault();
                openVideoExternal(video);
            } else {
                markWatched(video.bvid);
            }
        });
        titleEl.appendChild(titleLink);

        const footer = document.createElement("div");
        footer.className = "card-footer";

        const upLink = document.createElement("a");
        upLink.className = "up-link";
        upLink.href = video.owner?.space_url || video.uri;
        upLink.target = "_blank";
        upLink.rel = "noopener noreferrer";
        upLink.tabIndex = -1;
        upLink.title = `前往 UP 主主页：${video.owner?.name || ""}`;
        upLink.addEventListener("click", (e) => e.stopPropagation());

        if (video.owner?.face) {
            const avatar = document.createElement("img");
            avatar.className = "up-avatar";
            avatar.src = video.owner.face;
            avatar.alt = "";
            avatar.loading = "lazy";
            avatar.referrerPolicy = "no-referrer";
            upLink.appendChild(avatar);
        }

        const upName = document.createElement("span");
        upName.className = "up-name";
        upName.textContent = video.owner?.name || "未知UP主";
        upLink.appendChild(upName);

        const pubTime = document.createElement("span");
        pubTime.className = "pub-time";
        pubTime.textContent = formatRelativeTime(video.pubdate);

        footer.append(upLink, pubTime);
        body.append(titleEl, footer);
        card.append(thumbWrap, body);

        // Card interactions
        card.addEventListener("focus", () => {
            setFocusedIndex(index, false);
        });

        card.addEventListener("click", () => {
            setFocusedIndex(index, false);
            if (state.clickMode === "preview") {
                openPreviewAt(index);
            } else {
                openVideoExternal(video);
            }
        });

        return card;
    }

    // ==================== Storyboard Hover Scrubbing ====================
    async function getVideoshot(bvid) {
        if (!bvid) return null;
        if (videoshotCache.has(bvid)) return videoshotCache.get(bvid);
        if (videoshotInFlight.has(bvid)) return videoshotInFlight.get(bvid);

        const promise = (async () => {
            try {
                const { ok, data } = await apiFetch(`/api/video/videoshot?bvid=${encodeURIComponent(bvid)}`);
                if (ok && data.ok && data.available && data.images?.length) {
                    videoshotCache.set(bvid, data);
                    return data;
                }
                videoshotCache.set(bvid, null);
                return null;
            } catch {
                return null;
            } finally {
                videoshotInFlight.delete(bvid);
            }
        })();

        videoshotInFlight.set(bvid, promise);
        return promise;
    }

    function attachStoryboard(thumbWrap, sbLayer, sbFill, sbTime, video) {
        if (IS_TOUCH) return;
        let hoverTimer = null;
        let active = false;
        let shotData = null;
        let lastClientX = 0;

        function paintFrame(clientX) {
            if (!active || !shotData || !shotData.images?.length) return;
            const rect = thumbWrap.getBoundingClientRect();
            if (rect.width <= 0) return;

            const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
            const total = Math.max(1, shotData.total_frames || shotData.x_len * shotData.y_len);
            const frameIdx = Math.min(total - 1, Math.floor(ratio * total));

            const xLen = shotData.x_len || 10;
            const yLen = shotData.y_len || 10;
            const perSheet = xLen * yLen;
            const sheetIdx = Math.min(shotData.images.length - 1, Math.floor(frameIdx / perSheet));
            const localIdx = frameIdx % perSheet;
            const row = Math.floor(localIdx / xLen);
            const col = localIdx % xLen;

            const posX = xLen > 1 ? (col / (xLen - 1)) * 100 : 0;
            const posY = yLen > 1 ? (row / (yLen - 1)) * 100 : 0;
            const sheetUrl = shotData.images[sheetIdx];

            if (sbLayer.dataset.sheet !== sheetUrl) {
                sbLayer.style.backgroundImage = `url("${sheetUrl}")`;
                sbLayer.dataset.sheet = sheetUrl;
            }
            sbLayer.style.backgroundSize = `${xLen * 100}% ${yLen * 100}%`;
            sbLayer.style.backgroundPosition = `${posX}% ${posY}%`;
            sbFill.style.width = `${(ratio * 100).toFixed(1)}%`;

            const ts =
                shotData.index && typeof shotData.index[frameIdx] === "number"
                    ? shotData.index[frameIdx]
                    : Math.round(ratio * (video.duration || 0));
            sbTime.textContent = `${formatSeconds(ts)} / ${video.duration_str || formatSeconds(video.duration)}`;
            thumbWrap.classList.add("scrubbing");
        }

        thumbWrap.addEventListener("mouseenter", (e) => {
            if (!state.storyboardEnabled) return;
            active = true;
            lastClientX = e.clientX;
            const delay = videoshotCache.has(video.bvid) ? 80 : 320;
            hoverTimer = setTimeout(async () => {
                if (!active) return;
                const data = await getVideoshot(video.bvid);
                if (!active || !data) return;
                shotData = data;
                // Preload first sprite sheet cleanly before showing
                const pre = new Image();
                pre.referrerPolicy = "no-referrer";
                pre.onload = () => {
                    if (active) paintFrame(lastClientX);
                };
                pre.src = data.images[0];
            }, delay);
        });

        thumbWrap.addEventListener("mousemove", (e) => {
            if (!active) return;
            lastClientX = e.clientX;
            if (shotData) paintFrame(e.clientX);
        });

        thumbWrap.addEventListener("mouseleave", () => {
            active = false;
            clearTimeout(hoverTimer);
            hoverTimer = null;
            thumbWrap.classList.remove("scrubbing");
        });
    }

    // ==================== AI Video Summary Modal ====================
    async function openSummaryModal(video) {
        if (!video || !video.bvid) return;
        state.summaryVideo = video;
        els.summaryModalTitle.textContent = `✨ ${video.title}`;
        els.summaryModalSub.textContent = `UP 主：${video.owner?.name || "未知"} · ${video.bvid}`;
        els.summaryOpenBili.href = video.uri;
        els.summaryModalBody.innerHTML = '<div class="summary-loading">正在请求 B 站官方 AI 摘要与视频信息...</div>';
        openModal("summaryModal");

        let data = summaryCache.get(video.bvid);
        if (!data) {
            try {
                const params = new URLSearchParams({
                    bvid: video.bvid,
                    cid: String(video.cid || 0),
                    up_mid: String(video.owner?.mid || 0),
                });
                const res = await apiFetch(`/api/video/summary?${params.toString()}`);
                if (!res.ok || !res.data.ok) {
                    els.summaryModalBody.innerHTML = "";
                    const err = document.createElement("div");
                    err.className = "summary-unavailable";
                    err.textContent = res.data?.error || "获取 AI 摘要失败，请稍后重试。";
                    els.summaryModalBody.appendChild(err);
                    return;
                }
                data = res.data;
                summaryCache.set(video.bvid, data);
            } catch {
                els.summaryModalBody.innerHTML = '<div class="summary-unavailable">网络错误，无法获取 AI 摘要。</div>';
                return;
            }
        }

        // Ignore stale response if user switched to another video
        if (state.summaryVideo?.bvid !== video.bvid) return;
        renderSummaryBody(video, data);
    }

    function renderSummaryBody(video, data) {
        els.summaryModalBody.innerHTML = "";
        const frag = document.createDocumentFragment();

        // Full stats bar
        const statsBar = document.createElement("div");
        statsBar.className = "summary-stats-bar";
        const st = data.stat || video.stat || {};
        const statItems = [
            data.tname ? `分区：${data.tname}` : null,
            `播放 ${formatCount(st.view)}`,
            `点赞 ${formatCount(st.like)}`,
            st.coin ? `投币 ${formatCount(st.coin)}` : null,
            st.favorite ? `收藏 ${formatCount(st.favorite)}` : null,
            `弹幕 ${formatCount(st.danmaku)}`,
        ].filter(Boolean);
        statItems.forEach((txt) => {
            const chip = document.createElement("span");
            chip.className = "summary-stat-chip";
            chip.textContent = txt;
            statsBar.appendChild(chip);
        });
        frag.appendChild(statsBar);

        if (data.has_summary) {
            if (data.summary) {
                const box = document.createElement("div");
                box.className = "summary-box";
                const lbl = document.createElement("div");
                lbl.className = "summary-box-label";
                lbl.textContent = "✨ B 站官方 AI 核心摘要";
                const text = document.createElement("div");
                text.className = "summary-box-text";
                text.textContent = data.summary;
                box.append(lbl, text);
                frag.appendChild(box);
            }

            if (Array.isArray(data.outline) && data.outline.length > 0) {
                data.outline.forEach((sec) => {
                    const card = document.createElement("div");
                    card.className = "outline-section";

                    const header = document.createElement("div");
                    header.className = "outline-section-header";

                    const secTs = document.createElement("button");
                    secTs.type = "button";
                    secTs.className = "ts-chip";
                    secTs.textContent = sec.time_str || formatSeconds(sec.timestamp);
                    secTs.title = "点击在站内播放器从此时间点开始预览";
                    secTs.addEventListener("click", () => {
                        closeModal("summaryModal");
                        openPreviewByVideo(video, sec.timestamp || 0);
                    });

                    const secTitle = document.createElement("span");
                    secTitle.textContent = sec.title || "章节要点";
                    header.append(secTs, secTitle);
                    card.appendChild(header);

                    if (Array.isArray(sec.parts) && sec.parts.length > 0) {
                        const partsWrap = document.createElement("div");
                        partsWrap.className = "outline-parts";
                        sec.parts.forEach((p) => {
                            const row = document.createElement("div");
                            row.className = "outline-part";

                            const pTs = document.createElement("button");
                            pTs.type = "button";
                            pTs.className = "ts-chip";
                            pTs.textContent = p.time_str || formatSeconds(p.timestamp);
                            pTs.title = "点击跳转到此时间点播放";
                            pTs.addEventListener("click", () => {
                                closeModal("summaryModal");
                                openPreviewByVideo(video, p.timestamp || 0);
                            });

                            const pText = document.createElement("span");
                            pText.textContent = p.content;
                            row.append(pTs, pText);
                            partsWrap.appendChild(row);
                        });
                        card.appendChild(partsWrap);
                    }
                    frag.appendChild(card);
                });
            }
        } else {
            const note = document.createElement("div");
            note.className = "summary-unavailable";
            note.textContent = data.unavailable_reason || "该视频暂无 B 站 AI 摘要。";
            frag.appendChild(note);
        }

        // Video official description
        const descBox = document.createElement("div");
        descBox.className = "summary-desc-box";
        const descLbl = document.createElement("div");
        descLbl.className = "summary-box-label";
        descLbl.style.color = "var(--text-muted)";
        descLbl.textContent = "视频原简介";
        const descText = document.createElement("div");
        descText.className = "summary-desc-text";
        descText.textContent = data.desc || "该视频暂无简介";
        descBox.append(descLbl, descText);
        frag.appendChild(descBox);

        els.summaryModalBody.appendChild(frag);
    }

    function openVideoExternal(video, startSeconds = 0) {
        if (!video) return;
        markWatched(video.bvid);
        const webUrl = startSeconds > 0 ? `${video.uri}?t=${Math.floor(startSeconds)}` : video.uri;
        if (IS_ANDROID && state.androidOpenApp !== "off" && video.bvid) {
            const deepLink = `bilibili://video/${encodeURIComponent(video.bvid)}`;
            let appOpened = false;
            const onVisChange = () => {
                if (document.hidden) {
                    appOpened = true;
                    clearTimeout(fallbackTimer);
                }
            };
            document.addEventListener("visibilitychange", onVisChange, { once: true });
            const fallbackTimer = setTimeout(() => {
                document.removeEventListener("visibilitychange", onVisChange);
                if (!appOpened && !document.hidden) {
                    window.open(webUrl, "_blank", "noopener,noreferrer");
                }
            }, 1200);
            window.location.href = deepLink;
            return;
        }
        window.open(webUrl, "_blank", "noopener,noreferrer");
    }

    function updateMobileFilterIndicator() {
        if (!els.mobileFilterDot) return;
        const active = Boolean(
            state.search.trim() ||
            state.duration !== "all" ||
            state.hideWatched ||
            state.highLike ||
            state.sort !== "default"
        );
        els.mobileFilterDot.classList.toggle("hidden", !active);
    }

    function renderGrid(resetFocus = true) {
        updateMobileFilterIndicator();
        if (!state.batch) return;
        const videos = computeFilteredVideos();
        const totalInBatch = state.batch.videos?.length || 0;

        const isFiltered = videos.length !== totalInBatch;
        els.filterSummary.classList.toggle("hidden", !isFiltered && state.lastExemptCount === 0);
        if (isFiltered || state.lastExemptCount > 0) {
            const exemptNote =
                state.lastExemptCount > 0 ? `（其中 ${state.lastExemptCount} 个短视频命中豁免标签）` : "";
            els.filterSummaryText.textContent = `筛选结果：显示 ${videos.length} / ${totalInBatch} 个视频${exemptNote}`;
        }

        els.videoGrid.innerHTML = "";
        if (videos.length === 0) {
            els.emptyState.classList.remove("hidden");
            els.emptyTitle.textContent = totalInBatch === 0 ? "本批暂无可展示的视频" : "当前筛选条件下没有视频";
            els.emptySubtitle.textContent =
                totalInBatch === 0
                    ? "可能触发了风控或网络异常，请尝试重新拉取。"
                    : "试试放宽搜索词/时长筛选，或者直接切换下一批。";
            state.focusedIndex = -1;
            pushRemoteState();
            return;
        }

        els.emptyState.classList.add("hidden");
        const frag = document.createDocumentFragment();
        videos.forEach((v, idx) => frag.appendChild(buildVideoCard(v, idx)));
        els.videoGrid.appendChild(frag);

        if (resetFocus) {
            state.focusedIndex = -1;
        } else if (state.focusedIndex >= 0) {
            const clamped = Math.min(state.focusedIndex, videos.length - 1);
            const wasGridFocused = Boolean(
                document.activeElement &&
                (document.activeElement === document.body || document.activeElement.closest("#videoGrid"))
            );
            setFocusedIndex(clamped, wasGridFocused);
        }
        pushRemoteState();
    }

    // ==================== Keyboard Grid Navigation ====================
    function getGridColumns() {
        const style = window.getComputedStyle(els.videoGrid);
        const cols = style.getPropertyValue("grid-template-columns");
        if (!cols || cols === "none") return 1;
        return cols.trim().split(/\s+/).length;
    }

    function setFocusedIndex(idx, shouldFocusDom = true) {
        const cards = els.videoGrid.querySelectorAll(".video-card");
        if (cards.length === 0) {
            state.focusedIndex = -1;
            return;
        }
        const clamped = Math.max(0, Math.min(idx, cards.length - 1));
        cards.forEach((c, i) => {
            const active = i === clamped;
            c.classList.toggle("focused", active);
            c.setAttribute("tabindex", active ? "0" : "-1");
        });
        state.focusedIndex = clamped;
        if (shouldFocusDom) {
            const target = cards[clamped];
            target.focus({ preventScroll: true });
            target.scrollIntoView({ behavior: "auto", block: "nearest" });
        }
        pushRemoteState();
    }

    function moveSelection(delta) {
        const count = state.filteredVideos.length;
        if (count === 0) return;
        if (state.focusedIndex < 0) {
            setFocusedIndex(0, true);
            return;
        }
        setFocusedIndex(state.focusedIndex + delta, true);
    }

    function snapToFirstVideo() {
        window.scrollTo(0, 0);
        if (els.videoGrid) {
            els.videoGrid.classList.remove("batch-enter");
            void els.videoGrid.offsetWidth;
            els.videoGrid.classList.add("batch-enter");
        }
        if (state.filteredVideos.length > 0) {
            setFocusedIndex(0, true);
        }
    }

    // ==================== Status & Auth UI ====================
    function updateStatusUI(status) {
        if (!status) return;
        state.status = status;

        // Preload indicator (most relevant on rcmd channel)
        els.preloadPill.classList.toggle("hidden", state.channel !== "rcmd");
        els.preloadDot.className = "status-indicator";
        if (status.initializing) {
            els.preloadDot.classList.add("loading");
            els.preloadText.textContent = "首次加载中...";
        } else if (status.has_next) {
            els.preloadDot.classList.add("ready");
            els.preloadText.textContent = `下一批就绪 (${status.next_count})`;
        } else if (status.is_preloading) {
            els.preloadDot.classList.add("loading");
            els.preloadText.textContent = "后台备货中...";
        } else if (status.last_error) {
            els.preloadDot.classList.add("error");
            els.preloadText.textContent = "备货失败 · 重试";
        } else {
            els.preloadText.textContent = "待命";
        }

        updateChannelControlsUI();

        // Error banner
        if (state.channel === "rcmd") {
            if (status.last_error && !state.batch) {
                els.errorBannerText.textContent = status.last_error;
                els.errorBanner.classList.remove("hidden");
            } else if (status.last_error && !status.has_next && !status.is_preloading) {
                els.errorBannerText.textContent = `后台预加载异常：${status.last_error}`;
                els.errorBanner.classList.remove("hidden");
            } else {
                els.errorBanner.classList.add("hidden");
            }
        }

        // Settings sync
        if (status.pages_per_batch) {
            els.pagesPerBatchSelect.value = String(status.pages_per_batch);
        }

        if (
            state.channel === "rcmd" &&
            status.next_ready_in_buffer &&
            !state.prefetchedNext &&
            !state.isPrefetchingNext
        ) {
            prefetchNextToClient();
        }

        updateAuthUI(status.auth);
        updateCacheStats();
    }

    function updateChannelControlsUI() {
        const ch = state.channel;
        const st = state.status;
        const b = state.batch;

        let hasPrev = false;
        let nextGlow = false;
        let nextLabel = "下一批";
        let bottomNext = "加载下一批视频 (Alt + M)";

        if (ch === "rcmd") {
            hasPrev = Boolean(st?.has_prev);
            nextGlow = Boolean(st?.has_next);
            nextLabel = st?.has_next ? "秒切下一批" : "下一批";
            bottomNext = st?.has_next
                ? `秒切下一批预备视频 (${st.next_count} 个待命 · Alt + M)`
                : "加载下一批推荐视频 (Alt + M)";
            if (b) {
                const histStr = st && st.history_total > 1 ? ` (${st.history_position}/${st.history_total})` : "";
                els.batchMeta.textContent =
                    `首页推荐 · 第 ${b.id} 批${histStr} · ${b.count} 个视频 · ${b.fetched_at}` +
                    (b.filtered_ads || b.duplicates_skipped
                        ? ` · 滤广告 ${b.filtered_ads} / 去重 ${b.duplicates_skipped}`
                        : "");
            }
        } else if (ch === "discovery") {
            const dc = state.channels.discovery;
            hasPrev = dc.cursor > 0;
            nextGlow = true;
            nextLabel = dc.q ? "下一页探索" : "换一批硬核";
            bottomNext = dc.q ? "加载下一页自定义探索 (Alt + M)" : "换一批破茧硬核专题 (Alt + M)";
            if (b) {
                const pos = dc.history.length > 1 ? ` (${dc.cursor + 1}/${dc.history.length})` : "";
                els.batchMeta.textContent =
                    `破茧·硬核${pos} · ${b.count} 个干货视频` +
                    (b.spam_filtered ? ` · 已过滤低质/营销 ${b.spam_filtered} 条` : "");
            }
            renderDiscoveryTopics(b?.topics || []);
        } else if (ch === "following") {
            const fc = state.channels.following;
            hasPrev = fc.cursor > 0;
            nextLabel = "下一页动态";
            bottomNext = "加载更多关注动态视频 (Alt + M)";
            if (b) {
                els.batchMeta.textContent = `关注动态 · 第 ${fc.cursor + 1} 页 · ${b.count} 个最新视频`;
            }
        } else if (ch === "popular") {
            const pc = state.channels.popular;
            hasPrev = pc.cursor > 0;
            nextLabel = "下一页热门";
            bottomNext = "加载下一页综合热门 (Alt + M)";
            if (b) {
                els.batchMeta.textContent = `综合热门 · 第 ${b.pn || pc.cursor + 1} 页 · ${b.count} 个视频`;
            }
        } else if (ch === "toview") {
            hasPrev = false;
            nextLabel = "刷新列表";
            bottomNext = "重新同步官方稍后再看列表 (Alt + M)";
            if (b) {
                els.batchMeta.textContent = `官方稍后再看 · 共 ${b.count} 个待看视频`;
            }
        }

        els.prevBatchBtn.disabled = !hasPrev || state.isLoadingBatch;
        els.bottomPrevBtn.disabled = !hasPrev || state.isLoadingBatch;
        if (els.mobilePrevBtn) els.mobilePrevBtn.disabled = !hasPrev || state.isLoadingBatch;
        els.nextBatchBtn.classList.toggle("ready-glow", nextGlow);
        els.bottomNextBtn.classList.toggle("ready-glow", nextGlow);
        if (els.mobileNextBtn) {
            els.mobileNextBtn.classList.toggle("ready-glow", nextGlow);
            els.mobileNextBtn.disabled = Boolean(state.isLoadingBatch);
        }

        if (!state.isLoadingBatch) {
            els.nextBatchLabel.textContent = nextLabel;
            els.bottomNextText.textContent = bottomNext;
            if (els.mobileNextLabel) {
                if (ch === "rcmd") {
                    els.mobileNextLabel.textContent = st?.has_next ? `秒切 (${st.next_count})` : "下一批";
                } else {
                    els.mobileNextLabel.textContent = nextLabel;
                }
            }
        }
        pushRemoteState();
    }

    function renderDiscoveryTopics(topics) {
        els.discoveryTopics.innerHTML = "";
        if (!topics || topics.length === 0) return;
        const lbl = document.createElement("span");
        lbl.textContent = "本批专题：";
        els.discoveryTopics.appendChild(lbl);
        topics.forEach((t) => {
            const pill = document.createElement("span");
            pill.className = "topic-pill";
            pill.textContent = t;
            els.discoveryTopics.appendChild(pill);
        });
    }

    function updateAuthUI(auth) {
        if (!auth) return;
        if (auth.is_login) {
            els.authDot.className = "auth-dot logged-in hidden";
            if (auth.face) {
                els.authAvatar.src = auth.face;
                els.authAvatar.classList.remove("hidden");
            }
            els.authText.textContent = auth.uname || "已登录";
            els.authBanner.classList.add("hidden");
        } else {
            els.authAvatar.classList.add("hidden");
            els.authDot.className = "auth-dot expired";
            els.authText.textContent = auth.has_sessdata ? "Cookie 失效 · 登录" : "游客模式 · 登录";
            if (!state.bannerDismissed && auth.checked_at) {
                els.authBannerText.textContent =
                    auth.message || "当前为游客推荐模式，扫码或粘贴 Cookie 可恢复个性化推荐。";
                els.authBanner.classList.remove("hidden");
            }
        }

        // Sync inside Auth Modal too
        if (auth.is_login) {
            if (auth.face) {
                els.modalAuthAvatar.src = auth.face;
                els.modalAuthAvatar.classList.remove("hidden");
            }
            els.modalAuthName.textContent =
                auth.uname + (auth.vip_label ? ` · ${auth.vip_label}` : "");
            els.modalAuthDesc.textContent = `UID: ${auth.mid} · Cookie 含 ${auth.cookie_keys_count} 个字段 · 个性化推荐已生效`;
        } else {
            els.modalAuthAvatar.classList.add("hidden");
            els.modalAuthName.textContent = auth.has_sessdata ? "登录态已过期" : "当前未登录（游客模式）";
            els.modalAuthDesc.textContent = auth.message || "扫码或粘贴 Cookie 后将自动保存到 private/cookie.txt";
        }
        // Sync auto-refresh card
        const enabled = Boolean(auth.auto_refresh_enabled && auth.is_login);
        els.refreshBadge.className = "refresh-badge " + (enabled ? "enabled" : "disabled");
        els.refreshBadge.textContent = enabled ? "自动续期：已开启" : "自动续期：未开启";

        if (enabled) {
            els.refreshSummary.textContent =
                auth.last_refresh_result || "已保存 refresh_token，启动及每 12 小时自动检测续期";
            const parts = [];
            if (auth.last_refresh_check_at) {
                parts.push(`上次检测: ${formatDateTime(auth.last_refresh_check_at)}`);
            }
            if (auth.last_refresh_at) {
                parts.push(`上次续期: ${formatDateTime(auth.last_refresh_at)} (累计 ${auth.refresh_count || 0} 次)`);
            } else {
                parts.push("只要在过期前打开过本脚本，将自动静默顺延登录态");
            }
            els.refreshMeta.textContent = parts.join(" · ");
        } else if (auth.is_login && !auth.has_refresh_token) {
            els.refreshSummary.textContent = "缺少 refresh_token，到期后需重新登录";
            els.refreshMeta.textContent = "建议切换下方「扫码登录」获取独立长期会话与 refresh_token";
        } else {
            els.refreshSummary.textContent = "扫码登录后自动开启（无需额外操作）";
            els.refreshMeta.textContent = auth.last_refresh_result || "扫码登录会保存独立 refresh_token，启动时自动检测并续期";
        }
        els.manualRefreshCheckBtn.disabled = !auth.is_login;

        const isLoginNow = Boolean(auth.is_login);
        if (state.lastAuthLogin !== isLoginNow) {
            state.lastAuthLogin = isLoginNow;
            updateWatchLaterUI();
        }
    }

    function updateCacheStats() {
        const backendSeen = state.status?.total_seen || 0;
        els.cacheStatsText.textContent = `本地已看记录: ${state.watched.size} 条 · 后端去重池: ${backendSeen} 条`;
    }

    // ==================== Backend Feed & Multi-Channel Calls ====================
    async function loadCurrentBatch() {
        if (state.isLoadingInitial) return;
        clearTimeout(state.initTimer);
        state.isLoadingInitial = true;

        if (!state.rcmdBatch && state.channel === "rcmd" && !els.videoGrid.querySelector(".skeleton-card")) {
            renderSkeletons(12);
        }

        try {
            const { data } = await apiFetch("/api/feed/current?wait=1");
            if (data.batch) {
                state.initRetryCount = 0;
                els.errorBanner.classList.add("hidden");
                state.rcmdBatch = data.batch;
                if (state.channel === "rcmd") {
                    state.batch = data.batch;
                    updateStatusUI(data.status);
                    renderGrid(true);
                    snapToFirstVideo();
                } else {
                    updateStatusUI(data.status);
                }
            } else {
                updateStatusUI(data.status);
                if (data.initializing) {
                    if (state.channel === "rcmd") {
                        els.batchMeta.textContent = "正在极速初始化抓取中，视频加载完成后将自动展示...";
                    }
                    state.initTimer = setTimeout(loadCurrentBatch, 600);
                } else if (data.status?.has_current) {
                    state.initTimer = setTimeout(loadCurrentBatch, 200);
                } else if (!data.status?.last_error && state.initRetryCount < 3) {
                    state.initRetryCount += 1;
                    apiFetch("/api/feed/preload", { method: "POST" }).catch(() => {});
                    state.initTimer = setTimeout(loadCurrentBatch, 800);
                } else if (state.channel === "rcmd") {
                    els.videoGrid.innerHTML = "";
                    els.emptyState.classList.remove("hidden");
                    els.emptyTitle.textContent = "初始化抓取未成功";
                    els.emptySubtitle.textContent = data.status?.last_error || "请检查网络后点击重试。";
                }
            }
        } catch {
            state.initRetryCount += 1;
            if (state.channel === "rcmd") {
                els.batchMeta.textContent = "正在等待本地服务就绪，稍后自动加载...";
            }
            if (state.initRetryCount >= 3) {
                els.errorBannerText.textContent = "无法连接到本地 Flask 服务，请确认脚本仍在运行。";
                els.errorBanner.classList.remove("hidden");
            }
            if (state.initRetryCount <= 20) {
                state.initTimer = setTimeout(loadCurrentBatch, 1000);
            }
        } finally {
            state.isLoadingInitial = false;
        }
    }

    async function switchChannel(channel, forceReload = false) {
        if (!CHANNEL_LIST.includes(channel)) return;
        state.channel = channel;
        state.hiddenBvids.clear();
        els.errorBanner.classList.add("hidden");

        els.channelTabs.querySelectorAll(".channel-tab").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.channel === channel);
        });
        els.discoveryBar.classList.toggle("hidden", channel !== "discovery");
        els.preloadPill.classList.toggle("hidden", channel !== "rcmd");

        if (channel === "rcmd") {
            if (state.rcmdBatch && !forceReload) {
                state.batch = state.rcmdBatch;
                updateChannelControlsUI();
                renderGrid(true);
            } else {
                await loadCurrentBatch();
            }
            return;
        }

        if (channel === "discovery") {
            const dc = state.channels.discovery;
            if (!forceReload && dc.cursor >= 0 && dc.history[dc.cursor]) {
                state.batch = dc.history[dc.cursor];
                updateChannelControlsUI();
                renderGrid(true);
                return;
            }
            await fetchDiscoveryBatch(true);
            return;
        }

        if (channel === "following") {
            const fc = state.channels.following;
            if (!forceReload && fc.cursor >= 0 && fc.history[fc.cursor]) {
                state.batch = fc.history[fc.cursor];
                updateChannelControlsUI();
                renderGrid(true);
                return;
            }
            await fetchFollowingNext(true);
            return;
        }

        if (channel === "popular") {
            const pc = state.channels.popular;
            if (!forceReload && pc.cursor >= 0 && pc.history[pc.cursor]) {
                state.batch = pc.history[pc.cursor];
                updateChannelControlsUI();
                renderGrid(true);
                return;
            }
            await fetchPopularNext(true);
            return;
        }

        if (channel === "toview") {
            const tc = state.channels.toview;
            if (!forceReload && tc.batch) {
                state.batch = tc.batch;
                updateChannelControlsUI();
                renderGrid(true);
                return;
            }
            await fetchOfficialToview();
        }
    }

    function setBatchLoading(loading, shortLabel = "", longLabel = "") {
        state.isLoadingBatch = loading;
        els.nextBatchBtn.disabled = loading;
        els.bottomNextBtn.disabled = loading;
        if (els.mobileNextBtn) els.mobileNextBtn.disabled = loading;
        if (loading && shortLabel) {
            els.nextBatchLabel.textContent = shortLabel;
            if (els.mobileNextLabel) els.mobileNextLabel.textContent = shortLabel;
        }
        if (loading && longLabel) {
            els.bottomNextText.textContent = longLabel;
        }
    }

    async function fetchDiscoveryBatch(resetHistory = false) {
        if (state.isLoadingBatch) return;
        const dc = state.channels.discovery;
        if (resetHistory) {
            dc.history = [];
            dc.cursor = -1;
            dc.page = 1;
        } else if (dc.cursor < dc.history.length - 1) {
            dc.cursor += 1;
            state.batch = dc.history[dc.cursor];
            updateChannelControlsUI();
            renderGrid(true);
            snapToFirstVideo();
            return;
        }

        setBatchLoading(true, "深挖中...", "正在跨专题筛选高质量硬核视频...");
        if (resetHistory || !state.batch) renderSkeletons(12);

        try {
            const params = new URLSearchParams({
                track: dc.track,
                days: String(dc.days),
                sort: dc.sort,
                page: String(dc.page),
                min_duration: dc.q ? "60" : "180",
            });
            if (dc.q) params.set("q", dc.q);

            const { ok, data } = await apiFetch(`/api/channel/discovery?${params.toString()}`);
            if (ok && data.ok) {
                dc.history.push(data);
                if (dc.history.length > 12) dc.history.shift();
                dc.cursor = dc.history.length - 1;
                if (dc.q) dc.page += 1;
                state.batch = data;
                els.errorBanner.classList.add("hidden");
                updateChannelControlsUI();
                renderGrid(true);
                snapToFirstVideo();
                showToast(
                    `破茧探索完成：精选 ${data.count} 个硬核视频` +
                        (data.spam_filtered ? `（已过滤 ${data.spam_filtered} 条低质内容）` : ""),
                    "success"
                );
            } else {
                els.errorBannerText.textContent = data.error || "硬核探索拉取失败，请稍后重试";
                els.errorBanner.classList.remove("hidden");
                showToast(data.error || "硬核探索失败", "error");
            }
        } catch {
            showToast("网络异常，无法加载硬核探索", "error");
        } finally {
            setBatchLoading(false);
            updateChannelControlsUI();
        }
    }

    async function fetchFollowingNext(reset = false) {
        if (state.isLoadingBatch) return;
        const fc = state.channels.following;
        if (reset) {
            fc.history = [];
            fc.cursor = -1;
            fc.nextOffset = "";
            fc.hasMore = true;
        } else if (fc.cursor < fc.history.length - 1) {
            fc.cursor += 1;
            state.batch = fc.history[fc.cursor];
            updateChannelControlsUI();
            renderGrid(true);
            snapToFirstVideo();
            return;
        } else if (!fc.hasMore) {
            showToast("已经加载完所有近期关注动态了", "info");
            return;
        }

        setBatchLoading(true);
        if (reset) renderSkeletons(12);
        try {
            const q = fc.nextOffset ? `?offset=${encodeURIComponent(fc.nextOffset)}` : "";
            const { ok, data } = await apiFetch(`/api/channel/following${q}`);
            if (ok && data.ok) {
                fc.history.push(data);
                fc.cursor = fc.history.length - 1;
                fc.nextOffset = data.offset || "";
                fc.hasMore = Boolean(data.has_more);
                state.batch = data;
                els.errorBanner.classList.add("hidden");
                updateChannelControlsUI();
                renderGrid(true);
                snapToFirstVideo();
            } else {
                els.errorBannerText.textContent = data.error || "获取关注动态失败";
                els.errorBanner.classList.remove("hidden");
                els.videoGrid.innerHTML = "";
                if (data.code === -101) openAuthModal("qr");
            }
        } catch {
            showToast("网络异常，获取关注动态失败", "error");
        } finally {
            setBatchLoading(false);
            updateChannelControlsUI();
        }
    }

    async function fetchPopularNext(reset = false) {
        if (state.isLoadingBatch) return;
        const pc = state.channels.popular;
        if (reset) {
            pc.history = [];
            pc.cursor = -1;
            pc.nextPn = 1;
            pc.hasMore = true;
        } else if (pc.cursor < pc.history.length - 1) {
            pc.cursor += 1;
            state.batch = pc.history[pc.cursor];
            updateChannelControlsUI();
            renderGrid(true);
            snapToFirstVideo();
            return;
        }

        setBatchLoading(true);
        if (reset) renderSkeletons(12);
        try {
            const { ok, data } = await apiFetch(`/api/channel/popular?pn=${pc.nextPn}&ps=24`);
            if (ok && data.ok) {
                pc.history.push(data);
                pc.cursor = pc.history.length - 1;
                pc.nextPn += 1;
                pc.hasMore = Boolean(data.has_more);
                state.batch = data;
                els.errorBanner.classList.add("hidden");
                updateChannelControlsUI();
                renderGrid(true);
                snapToFirstVideo();
            } else {
                els.errorBannerText.textContent = data.error || "获取热门视频失败";
                els.errorBanner.classList.remove("hidden");
            }
        } catch {
            showToast("网络异常，获取热门视频失败", "error");
        } finally {
            setBatchLoading(false);
            updateChannelControlsUI();
        }
    }

    async function fetchOfficialToview() {
        if (state.isLoadingBatch) return;
        setBatchLoading(true);
        renderSkeletons(12);
        try {
            const { ok, data } = await apiFetch("/api/channel/toview");
            if (ok && data.ok) {
                state.channels.toview.batch = data;
                state.batch = data;
                els.errorBanner.classList.add("hidden");
                updateChannelControlsUI();
                renderGrid(true);
            } else {
                els.errorBannerText.textContent = data.error || "获取官方稍后再看失败";
                els.errorBanner.classList.remove("hidden");
                els.videoGrid.innerHTML = "";
                if (data.code === -101) openAuthModal("qr");
            }
        } catch {
            showToast("网络异常，获取官方稍后再看失败", "error");
        } finally {
            setBatchLoading(false);
            updateChannelControlsUI();
        }
    }

    async function removeFromOfficialToview(video) {
        try {
            const { ok, data } = await apiFetch("/api/watch-later/remove", {
                method: "POST",
                body: JSON.stringify({ aid: video.aid, bvid: video.bvid }),
            });
            if (ok && data.ok) {
                const tc = state.channels.toview;
                if (tc.batch?.videos) {
                    tc.batch.videos = tc.batch.videos.filter((v) => v.bvid !== video.bvid);
                    tc.batch.count = tc.batch.videos.length;
                }
                updateChannelControlsUI();
                renderGrid(false);
                showToast("已从 B 站官方「稍后再看」移除", "success");
            } else {
                showToast(data.error || "移除失败", "error");
            }
        } catch {
            showToast("网络异常，移除失败", "error");
        }
    }

    async function prefetchNextToClient() {
        if (state.channel !== "rcmd" || state.prefetchedNext || state.isPrefetchingNext) return;
        state.isPrefetchingNext = true;
        try {
            const { ok, data } = await apiFetch("/api/feed/peek-next");
            if (ok && data.ready && data.batch && data.batch.id !== state.rcmdBatch?.id) {
                state.prefetchedNext = data.batch;
            }
        } catch {
            // Silent ignore; switchToNextBatch will fall back to POST /api/feed/next
        } finally {
            state.isPrefetchingNext = false;
        }
    }

    async function switchToNextBatch() {
        if (state.channel === "discovery") {
            await fetchDiscoveryBatch(false);
            return;
        }
        if (state.channel === "following") {
            await fetchFollowingNext(false);
            return;
        }
        if (state.channel === "popular") {
            await fetchPopularNext(false);
            return;
        }
        if (state.channel === "toview") {
            await fetchOfficialToview();
            return;
        }

        if (state.isLoadingBatch) return;

        // Instant 0ms WAN switch when next batch was already prefetched into browser memory
        if (state.prefetchedNext && state.prefetchedNext.id !== state.rcmdBatch?.id) {
            const instantBatch = state.prefetchedNext;
            state.prefetchedNext = null;
            state.rcmdBatch = instantBatch;
            state.batch = instantBatch;
            state.hiddenBvids.clear();
            renderGrid(true);
            snapToFirstVideo();
            updateChannelControlsUI();
            showToast(`已秒切到第 ${instantBatch.id} 批（${instantBatch.count} 个视频）`, "success");

            apiFetch("/api/feed/next", { method: "POST" })
                .then(({ ok, data }) => {
                    if (ok && data.ok) {
                        if (data.batch && data.batch.id !== instantBatch.id) {
                            state.rcmdBatch = data.batch;
                            if (state.channel === "rcmd") {
                                state.batch = data.batch;
                                renderGrid(true);
                                snapToFirstVideo();
                            }
                        }
                        if (data.status) updateStatusUI(data.status);
                    }
                })
                .catch(() => {});
            return;
        }

        setBatchLoading(true, "加载中...", "正在拉取下一批视频...");

        try {
            const { ok, data } = await apiFetch("/api/feed/next", { method: "POST" });
            if (ok && data.ok && data.batch) {
                state.rcmdBatch = data.batch;
                state.batch = data.batch;
                state.hiddenBvids.clear();
                updateStatusUI(data.status);
                renderGrid(true);
                snapToFirstVideo();
                showToast(`已切换到第 ${data.batch.id} 批（${data.batch.count} 个视频）`, "success");
            } else {
                updateStatusUI(data.status);
                showToast(data.error || "加载下一批失败，请稍后重试", "error");
            }
        } catch {
            showToast("网络请求失败，无法加载下一批", "error");
        } finally {
            setBatchLoading(false);
            if (state.status) updateStatusUI(state.status);
        }
    }

    async function switchToPrevBatch() {
        if (state.isLoadingBatch) return;
        if (state.channel === "discovery" || state.channel === "following" || state.channel === "popular") {
            const bucket = state.channels[state.channel];
            if (bucket.cursor > 0) {
                bucket.cursor -= 1;
                state.batch = bucket.history[bucket.cursor];
                updateChannelControlsUI();
                renderGrid(true);
                snapToFirstVideo();
            } else {
                showToast("已经是当前频道的第一页了", "info");
            }
            return;
        }
        if (state.channel !== "rcmd") return;
        state.prefetchedNext = null;

        try {
            const { ok, data } = await apiFetch("/api/feed/prev", { method: "POST" });
            if (ok && data.ok && data.batch) {
                state.rcmdBatch = data.batch;
                state.batch = data.batch;
                updateStatusUI(data.status);
                renderGrid(true);
                snapToFirstVideo();
                showToast(`已返回第 ${data.batch.id} 批`, "info");
            } else {
                showToast(data.error || "已经是第一批了", "info");
            }
        } catch {
            showToast("返回上一批失败", "error");
        }
    }

    async function pollBackgroundStatus() {
        try {
            const { ok, data } = await apiFetch("/api/status");
            if (ok) {
                updateStatusUI(data);
                if (data.has_current && !state.rcmdBatch && !state.isLoadingInitial) {
                    loadCurrentBatch();
                }
            }
        } catch {
            // Silent retry on next tick
        }
    }

    // ==================== Embedded Preview Modal ====================
    function openPreviewAt(index) {
        const video = state.filteredVideos[index];
        if (!video) return;
        state.previewIndex = index;
        openPreviewByVideo(video);
    }

    function openPreviewByVideo(video, startSeconds = 0) {
        markWatched(video.bvid);
        state.previewVideo = video;
        els.previewTitle.textContent = video.title;
        const stats = video.stat?.view
            ? ` · 播放 ${formatCount(video.stat.view)} · 点赞 ${formatCount(video.stat.like)}`
            : "";
        els.previewSub.textContent = `UP 主：${video.owner?.name || "未知"}${stats}`;
        els.previewOpenBili.href = startSeconds > 0 ? `${video.uri}?t=${Math.floor(startSeconds)}` : video.uri;
        els.previewModal.dataset.bvid = video.bvid;

        // Official Bilibili embed player (supports optional timestamp jump &t=...)
        const tParam = startSeconds > 0 ? `&t=${Math.floor(startSeconds)}` : "";
        els.previewIframe.src =
            `https://player.bilibili.com/player.html?bvid=${encodeURIComponent(video.bvid)}` +
            `&autoplay=1&high_quality=1&danmaku=0${tParam}`;

        const hasListNav = state.previewIndex >= 0 && state.filteredVideos.length > 1;
        els.previewPrevBtn.disabled = !hasListNav || state.previewIndex <= 0;
        els.previewNextBtn.disabled = !hasListNav || state.previewIndex >= state.filteredVideos.length - 1;

        updatePreviewWatchLaterBtn(video.bvid);
        openModal("previewModal");
    }

    function updatePreviewWatchLaterBtn(bvidArg) {
        const bvid = bvidArg || els.previewModal.dataset.bvid;
        const saved = isWatchLater(bvid);
        els.previewWatchLaterBtn.textContent = saved ? "📌 已在稍后再看" : "📌 稍后再看";
    }

    // ==================== Modal & Drawer Management ====================
    function openModal(id) {
        $(id).classList.remove("hidden");
        document.body.style.overflow = "hidden";
        pushRemoteState();
    }

    function closeModal(id) {
        const modal = $(id);
        if (!modal || modal.classList.contains("hidden")) return;
        modal.classList.add("hidden");
        if (id === "previewModal") {
            els.previewIframe.src = "about:blank";
            if (state.focusedIndex >= 0) {
                setFocusedIndex(state.focusedIndex, true);
            }
        }
        if (id === "authModal") {
            stopQrPolling();
        }
        // Restore body scroll if no other modal/drawer is open
        const anyOpen = document.querySelector(".modal-backdrop:not(.hidden), .drawer:not(.hidden)");
        if (!anyOpen) document.body.style.overflow = "";
        pushRemoteState();
    }

    function closeAllOverlays() {
        ["previewModal", "summaryModal", "authModal", "settingsModal", "remoteModal", "helpModal"].forEach(closeModal);
        closeDrawer();
    }

    // ==================== Coordinate-Free Mobile Remote (SSE) ====================
    function updateRemotePresenceUI(remoteCount) {
        const count = Number(remoteCount) || 0;
        state.remoteCount = count;
        if (els.remoteBadge) {
            els.remoteBadge.textContent = String(count);
            els.remoteBadge.classList.toggle("hidden", count === 0);
        }
        if (els.remoteStatusText) {
            els.remoteStatusText.textContent = `已连接手机遥控器: ${count}`;
        }
    }

    async function openRemoteModal() {
        openModal("remoteModal");
        els.remoteQrBox.innerHTML = '<span class="muted-hint">生成中...</span>';
        els.remoteUrlText.textContent = "";
        updateRemotePresenceUI(state.remoteCount);
        try {
            const { ok, data } = await apiFetch("/api/remote/info");
            if (ok && data.ok) {
                els.remoteQrBox.innerHTML = data.qr_svg;
                els.remoteUrlText.textContent = data.remote_url;
                updateRemotePresenceUI(data.state?.remote_count ?? state.remoteCount);
            } else {
                els.remoteQrBox.innerHTML = '<span class="muted-hint">获取失败</span>';
            }
        } catch {
            els.remoteQrBox.innerHTML = '<span class="muted-hint">网络异常</span>';
        }
    }

    function pushRemoteState(force = false) {
        clearTimeout(state.remoteStateTimer);
        state.remoteStateTimer = setTimeout(async () => {
            const v =
                state.focusedIndex >= 0 && state.focusedIndex < state.filteredVideos.length
                    ? state.filteredVideos[state.focusedIndex]
                    : null;
            const payload = {
                channel: state.channel,
                batch_meta: els.batchMeta ? els.batchMeta.textContent : "",
                focused_index: state.focusedIndex,
                total_videos: state.filteredVideos.length,
                focused_video: v
                    ? {
                          bvid: v.bvid,
                          title: v.title,
                          pic_thumb: v.pic_thumb || v.pic || "",
                          duration_str: v.duration_str || "",
                          owner_name: v.owner?.name || "",
                      }
                    : null,
                preview_open: !els.previewModal.classList.contains("hidden"),
                summary_open: !els.summaryModal.classList.contains("hidden"),
            };
            const key = JSON.stringify(payload);
            if (!force && key === state.lastRemoteStateKey) return;
            state.lastRemoteStateKey = key;
            try {
                await apiFetch("/api/remote/state", {
                    method: "POST",
                    body: JSON.stringify(payload),
                });
            } catch {
                // Ignore transient errors
            }
        }, force ? 0 : 150);
    }

    async function handleRemoteCommand(action, value) {
        const previewOpen = !els.previewModal.classList.contains("hidden");
        const anyOverlayOpen = Boolean(document.querySelector(".modal-backdrop:not(.hidden), .drawer:not(.hidden)"));

        if (previewOpen) {
            if ((action === "left" || action === "preview_prev") && state.previewIndex > 0) {
                openPreviewAt(state.previewIndex - 1);
                pushRemoteState(true);
                return;
            }
            if (
                (action === "right" || action === "preview_next") &&
                state.previewIndex < state.filteredVideos.length - 1
            ) {
                openPreviewAt(state.previewIndex + 1);
                pushRemoteState(true);
                return;
            }
            if (action === "close") {
                closeAllOverlays();
                pushRemoteState(true);
                return;
            }
            if (action === "summary" && state.previewVideo) {
                closeModal("previewModal");
                openSummaryModal(state.previewVideo);
                pushRemoteState(true);
                return;
            }
            if (action === "open" && state.previewVideo) {
                const pv = state.previewVideo;
                markWatched(pv.bvid);
                try {
                    const { ok, data } = await apiFetch("/api/remote/open-bili", {
                        method: "POST",
                        body: JSON.stringify({ bvid: pv.bvid }),
                    });
                    if (ok && data.ok) showToast("已在电脑浏览器打开", "success");
                } catch {
                    // Ignore transient error
                }
                pushRemoteState(true);
                return;
            }
        }

        const ensureFocusedVideo = () => {
            if (state.filteredVideos.length === 0) return null;
            if (state.focusedIndex < 0) setFocusedIndex(0, true);
            return state.filteredVideos[state.focusedIndex] || null;
        };

        switch (action) {
            case "up":
                if (anyOverlayOpen) closeAllOverlays();
                moveSelection(-getGridColumns());
                break;
            case "down":
                if (anyOverlayOpen) closeAllOverlays();
                moveSelection(getGridColumns());
                break;
            case "left":
                if (anyOverlayOpen) closeAllOverlays();
                moveSelection(-1);
                break;
            case "right":
                if (anyOverlayOpen) closeAllOverlays();
                moveSelection(1);
                break;
            case "open": {
                if (anyOverlayOpen) closeAllOverlays();
                const v = ensureFocusedVideo();
                if (v) {
                    markWatched(v.bvid);
                    try {
                        const { ok, data } = await apiFetch("/api/remote/open-bili", {
                            method: "POST",
                            body: JSON.stringify({ bvid: v.bvid }),
                        });
                        if (ok && data.ok) showToast("已在电脑浏览器打开", "success");
                        else if (data.cloud_mode && state.focusedIndex >= 0) {
                            openPreviewAt(state.focusedIndex);
                            showToast("云端模式已自动切换为站内弹窗预览", "info");
                        } else showToast(data.error || "打开失败", "error");
                    } catch {
                        showToast("打开视频请求失败", "error");
                    }
                }
                break;
            }
            case "preview": {
                if (anyOverlayOpen) closeAllOverlays();
                const v = ensureFocusedVideo();
                if (v && state.focusedIndex >= 0) openPreviewAt(state.focusedIndex);
                break;
            }
            case "summary": {
                if (anyOverlayOpen) closeAllOverlays();
                const v = ensureFocusedVideo();
                if (v) openSummaryModal(v);
                break;
            }
            case "close":
                closeAllOverlays();
                break;
            case "next":
                closeAllOverlays();
                await switchToNextBatch();
                break;
            case "prev":
                closeAllOverlays();
                await switchToPrevBatch();
                break;
            case "watch_later": {
                const v = ensureFocusedVideo();
                if (v) toggleWatchLater(v);
                break;
            }
            case "hide": {
                const v = ensureFocusedVideo();
                if (v) {
                    if (state.channel === "toview" && v.is_toview) removeFromOfficialToview(v);
                    else hideVideo(v);
                }
                break;
            }
            case "channel":
                if (CHANNEL_LIST.includes(value)) {
                    closeAllOverlays();
                    await switchChannel(value);
                }
                break;
            case "scroll_top":
                window.scrollTo(0, 0);
                break;
        }
        pushRemoteState(true);
    }

    function connectRemoteStream() {
        if (typeof EventSource === "undefined") return;
        try {
            const es = new EventSource("/api/remote/stream?role=desktop");
            state.remoteES = es;
            es.onmessage = (e) => {
                try {
                    const evt = JSON.parse(e.data);
                    if (evt.type === "presence") {
                        updateRemotePresenceUI(evt.remote_count);
                        pushRemoteState(true);
                    } else if (evt.type === "command") {
                        handleRemoteCommand(evt.action, evt.value);
                    } else if (evt.type === "feed_ready") {
                        if (!state.rcmdBatch && !state.isLoadingInitial) {
                            loadCurrentBatch();
                        }
                    }
                } catch {
                    // Ignore malformed events
                }
            };
        } catch {
            // Ignore if browser blocks EventSource
        }
    }

    function openDrawer() {
        updateWatchLaterUI();
        els.watchLaterBackdrop.classList.remove("hidden");
        els.watchLaterDrawer.classList.remove("hidden");
        document.body.style.overflow = "hidden";
    }

    function closeDrawer() {
        els.watchLaterBackdrop.classList.add("hidden");
        els.watchLaterDrawer.classList.add("hidden");
        const anyOpen = document.querySelector(".modal-backdrop:not(.hidden)");
        if (!anyOpen) document.body.style.overflow = "";
    }

    // ==================== Auth Modal & QR Code Login ====================
    function switchAuthTab(tab) {
        document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.authTab === tab);
        });
        els.authTabQr.classList.toggle("hidden", tab !== "qr");
        els.authTabCookie.classList.toggle("hidden", tab !== "cookie");
        if (tab === "qr") {
            if (!state.qrKey) generateQrCode();
        } else {
            stopQrPolling();
        }
    }

    function openAuthModal(defaultTab = "qr") {
        openModal("authModal");
        switchAuthTab(defaultTab);
        recheckAuth(false);
    }

    async function recheckAuth(live = true) {
        try {
            const { ok, data } = await apiFetch(`/api/auth/status?live=${live ? 1 : 0}`);
            if (ok && data.auth) {
                updateAuthUI(data.auth);
                if (live) showToast(data.auth.is_login ? `登录有效：${data.auth.uname}` : data.auth.message, data.auth.is_login ? "success" : "info");
            }
        } catch {
            if (live) showToast("检测登录状态失败", "error");
        }
    }

    function stopQrPolling() {
        if (state.qrTimer) {
            clearInterval(state.qrTimer);
            state.qrTimer = null;
        }
        state.qrKey = "";
    }

    async function generateQrCode() {
        stopQrPolling();
        els.qrBox.innerHTML = '<span class="muted-hint">正在生成二维码...</span>';
        els.qrStatus.className = "qr-status";
        els.qrStatus.textContent = "正在请求 B 站登录二维码...";
        try {
            const { ok, data } = await apiFetch("/api/auth/qr/generate", { method: "POST" });
            if (!ok || !data.ok) {
                els.qrBox.innerHTML = '<span class="muted-hint">生成失败</span>';
                els.qrStatus.textContent = data.error || "无法生成二维码";
                return;
            }
            state.qrKey = data.qrcode_key;
            els.qrBox.innerHTML = data.svg;
            els.qrStatus.textContent = "请使用哔哩哔哩手机 App 扫描二维码";
            state.qrTimer = setInterval(pollQrCode, 2000);
        } catch {
            els.qrStatus.textContent = "网络异常，生成二维码失败";
        }
    }

    async function pollQrCode() {
        if (!state.qrKey) return;
        try {
            const { ok, data } = await apiFetch(
                `/api/auth/qr/poll?qrcode_key=${encodeURIComponent(state.qrKey)}`
            );
            if (!ok || !data.ok) return;

            els.qrStatus.className = `qr-status ${data.status || ""}`;
            els.qrStatus.textContent = data.message || "";

            if (data.status === "expired") {
                stopQrPolling();
            } else if (data.status === "success") {
                stopQrPolling();
                if (data.auth) updateAuthUI(data.auth);
                showToast(data.message || "登录成功！正在加载个性化推荐...", "success");
                state.rcmdBatch = null;
                state.prefetchedNext = null;
                state.batch = null;
                state.channels.following = { history: [], cursor: -1, nextOffset: "", hasMore: true };
                state.channels.toview = { batch: null };
                setTimeout(() => {
                    closeModal("authModal");
                    switchChannel("rcmd", true);
                }, 800);
            }
        } catch {
            // Keep polling on transient glitch
        }
    }

    async function manualRefreshCheck() {
        els.manualRefreshCheckBtn.disabled = true;
        els.manualRefreshCheckBtn.textContent = "检测中...";
        try {
            const { ok, data } = await apiFetch("/api/auth/refresh-check", {
                method: "POST",
                body: JSON.stringify({ force: true }),
            });
            if (data.auth) updateAuthUI(data.auth);
            showToast(
                data.message || (ok ? "检测完成" : "续期检测失败"),
                data.refreshed ? "success" : ok ? "info" : "error"
            );
        } catch {
            showToast("网络错误，续期检测失败", "error");
        } finally {
            els.manualRefreshCheckBtn.textContent = "立即检测续期";
            els.manualRefreshCheckBtn.disabled = !state.status?.auth?.is_login;
        }
    }

    async function saveManualCookie() {
        const raw = els.cookieInput.value.trim();
        const refreshToken = (els.refreshTokenInput?.value || "").trim();
        if (!raw) {
            showToast("请先粘贴 Cookie 字符串", "error");
            return;
        }
        els.saveCookieBtn.disabled = true;
        els.saveCookieBtn.textContent = "验证中...";
        try {
            const { ok, data } = await apiFetch("/api/auth/cookie", {
                method: "POST",
                body: JSON.stringify({ cookie: raw, refresh_token: refreshToken }),
            });
            if (ok && data.ok) {
                els.cookieInput.value = "";
                if (els.refreshTokenInput) els.refreshTokenInput.value = "";
                updateAuthUI(data.auth);
                showToast(
                    data.auth?.is_login
                        ? `Cookie 保存成功（${data.auth.uname}），正在刷新个性化推荐...`
                        : "Cookie 已保存，但登录态未激活，请确认包含有效 SESSDATA",
                    data.auth?.is_login ? "success" : "info"
                );
                state.rcmdBatch = null;
                state.prefetchedNext = null;
                state.batch = null;
                state.channels.following = { history: [], cursor: -1, nextOffset: "", hasMore: true };
                state.channels.toview = { batch: null };
                closeModal("authModal");
                switchChannel("rcmd", true);
            } else {
                showToast(data.error || "Cookie 保存失败", "error");
            }
        } catch {
            showToast("网络错误，保存失败", "error");
        } finally {
            els.saveCookieBtn.disabled = false;
            els.saveCookieBtn.textContent = "保存并验证 Cookie";
        }
    }

    function syncMinDurationControls() {
        if (els.durationFilter) {
            els.durationFilter.querySelectorAll("[data-duration]").forEach((btn) => {
                btn.classList.toggle("active", btn.dataset.duration === state.duration);
            });
        }
        if (els.minDurationInput) els.minDurationInput.value = String(state.minDurationMinutes);
        if (els.settingsMinDurationInput) els.settingsMinDurationInput.value = String(state.minDurationMinutes);
        if (els.settingsMinDurationToggle) {
            els.settingsMinDurationToggle.value = state.duration === "min" ? "on" : "off";
        }
    }

    function setDurationFilter(mode, syncPref = true) {
        state.duration = mode;
        state.minDurationActive = mode === "min";
        localStorage.setItem(STORAGE_KEYS.minDurationActive, state.minDurationActive ? "1" : "0");
        syncMinDurationControls();
        if (syncPref) {
            scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
        }
        renderGrid(true);
    }

    function applyMinDurationMinutes(rawValue, activateFilter = false) {
        const val = Number(rawValue);
        if (!Number.isFinite(val) || val < 0) return;
        const clamped = Math.min(600, Math.round(val * 10) / 10);
        state.minDurationMinutes = clamped;
        localStorage.setItem(STORAGE_KEYS.minDurationMinutes, String(clamped));
        if (els.minDurationInput && Number(els.minDurationInput.value) !== clamped) {
            els.minDurationInput.value = String(clamped);
        }
        if (els.settingsMinDurationInput && Number(els.settingsMinDurationInput.value) !== clamped) {
            els.settingsMinDurationInput.value = String(clamped);
        }
        if (activateFilter) {
            setDurationFilter("min");
        } else {
            scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
            if (state.duration === "min") renderGrid(true);
        }
    }

    // ==================== Event Bindings ====================
    function bindEvents() {
        // Channel tabs
        els.channelTabs.querySelectorAll(".channel-tab").forEach((btn) => {
            btn.addEventListener("click", () => switchChannel(btn.dataset.channel));
        });

        // Discovery (Break Echo Chamber) controls
        els.discoveryTrackControl.querySelectorAll(".seg-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                const dc = state.channels.discovery;
                dc.track = btn.dataset.track;
                dc.q = "";
                els.discoveryQueryInput.value = "";
                els.discoveryQueryClearBtn.classList.add("hidden");
                els.discoveryTrackControl.querySelectorAll(".seg-btn").forEach((b) =>
                    b.classList.toggle("active", b === btn)
                );
                fetchDiscoveryBatch(true);
            });
        });
        els.discoveryDaysSelect.addEventListener("change", () => {
            state.channels.discovery.days = Number(els.discoveryDaysSelect.value);
            fetchDiscoveryBatch(true);
        });
        els.discoverySortSelect.addEventListener("change", () => {
            state.channels.discovery.sort = els.discoverySortSelect.value;
            fetchDiscoveryBatch(true);
        });
        const runCustomDiscovery = () => {
            const q = els.discoveryQueryInput.value.trim();
            const dc = state.channels.discovery;
            dc.q = q;
            els.discoveryQueryClearBtn.classList.toggle("hidden", !q);
            fetchDiscoveryBatch(true);
        };
        els.discoveryQueryBtn.addEventListener("click", runCustomDiscovery);
        els.discoveryQueryInput.addEventListener("keydown", (e) => {
            if (e.key === "Enter") {
                e.preventDefault();
                runCustomDiscovery();
            }
        });
        els.discoveryQueryClearBtn.addEventListener("click", () => {
            state.channels.discovery.q = "";
            els.discoveryQueryInput.value = "";
            els.discoveryQueryClearBtn.classList.add("hidden");
            fetchDiscoveryBatch(true);
        });

        // Batch nav
        els.nextBatchBtn.addEventListener("click", switchToNextBatch);
        els.bottomNextBtn.addEventListener("click", switchToNextBatch);
        els.emptyNextBtn.addEventListener("click", switchToNextBatch);
        els.prevBatchBtn.addEventListener("click", switchToPrevBatch);
        els.bottomPrevBtn.addEventListener("click", switchToPrevBatch);
        els.scrollTopBtn.addEventListener("click", () => window.scrollTo(0, 0));

        // Preload status pill
        els.preloadPill.addEventListener("click", async () => {
            await apiFetch("/api/feed/preload", { method: "POST" });
            showToast("已检查/触发后台备货", "info");
            pollBackgroundStatus();
        });
        els.errorRetryBtn.addEventListener("click", async () => {
            if (state.channel === "rcmd") {
                await apiFetch("/api/feed/preload", { method: "POST" });
                if (!state.batch) loadCurrentBatch();
                else pollBackgroundStatus();
            } else {
                switchChannel(state.channel, true);
            }
        });

        // Auth controls
        els.authPill.addEventListener("click", () => openAuthModal("qr"));
        els.bannerQrBtn.addEventListener("click", () => openAuthModal("qr"));
        els.bannerCookieBtn.addEventListener("click", () => openAuthModal("cookie"));
        els.bannerCloseBtn.addEventListener("click", () => {
            state.bannerDismissed = true;
            sessionStorage.setItem(STORAGE_KEYS.bannerDismissed, "1");
            els.authBanner.classList.add("hidden");
        });
        els.recheckAuthBtn.addEventListener("click", () => recheckAuth(true));
        els.manualRefreshCheckBtn.addEventListener("click", manualRefreshCheck);
        els.refreshQrBtn.addEventListener("click", generateQrCode);
        els.saveCookieBtn.addEventListener("click", saveManualCookie);
        document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
            btn.addEventListener("click", () => switchAuthTab(btn.dataset.authTab));
        });

        // Theme, Drawer, Settings, Help
        els.themeBtn.addEventListener("click", () => applyTheme(state.theme === "dark" ? "light" : "dark"));
        els.watchLaterBtn.addEventListener("click", openDrawer);
        els.closeDrawerBtn.addEventListener("click", closeDrawer);
        els.watchLaterBackdrop.addEventListener("click", closeDrawer);
        els.clearWatchLaterBtn.addEventListener("click", () => {
            if (state.watchLater.length === 0) return;
            state.watchLater = [];
            saveJSON(STORAGE_KEYS.watchLater, []);
            scheduleUserDataSync({ watchLater: [] });
            updateWatchLaterUI();
            renderGrid(false);
            showToast("已清空本地「稍后再看」", "info");
        });

        const openSettingsModal = () => {
            renderBlocklists();
            renderExemptTags();
            syncMinDurationControls();
            updateCacheStats();
            els.clickModeSelect.value = state.clickMode;
            if (els.androidAppOpenSelect) els.androidAppOpenSelect.value = state.androidOpenApp;
            els.storyboardSelect.value = state.storyboardEnabled ? "on" : "off";
            openModal("settingsModal");
        };
        els.settingsBtn.addEventListener("click", openSettingsModal);
        if (els.mobilePrevBtn) els.mobilePrevBtn.addEventListener("click", switchToPrevBatch);
        if (els.mobileNextBtn) els.mobileNextBtn.addEventListener("click", switchToNextBatch);
        if (els.mobileWatchLaterBtn) els.mobileWatchLaterBtn.addEventListener("click", openDrawer);
        if (els.mobileSettingsBtn) els.mobileSettingsBtn.addEventListener("click", openSettingsModal);
        if (els.mobileFilterBtn && els.filterToolbar) {
            els.mobileFilterBtn.addEventListener("click", () => {
                const isOpen = els.filterToolbar.classList.toggle("mobile-open");
                els.mobileFilterBtn.classList.toggle("active", isOpen);
                els.mobileFilterBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
            });
        }
        els.remoteBtn.addEventListener("click", openRemoteModal);
        els.helpBtn.addEventListener("click", () => openModal("helpModal"));

        if (els.previewOpenBili) {
            els.previewOpenBili.addEventListener("click", (e) => {
                if (IS_ANDROID && state.androidOpenApp !== "off" && state.previewVideo) {
                    e.preventDefault();
                    openVideoExternal(state.previewVideo);
                }
            });
        }
        if (els.summaryOpenBili) {
            els.summaryOpenBili.addEventListener("click", (e) => {
                if (IS_ANDROID && state.androidOpenApp !== "off" && state.summaryVideo) {
                    e.preventDefault();
                    openVideoExternal(state.summaryVideo);
                }
            });
        }

        // Modal close buttons & backdrop clicks
        document.querySelectorAll("[data-close-modal]").forEach((btn) => {
            btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
        });
        document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
            backdrop.addEventListener("click", (e) => {
                if (e.target === backdrop) closeModal(backdrop.id);
            });
        });

        // Preview & Summary modal controls
        els.previewPrevBtn.addEventListener("click", () => {
            if (state.previewIndex > 0) openPreviewAt(state.previewIndex - 1);
        });
        els.previewNextBtn.addEventListener("click", () => {
            if (state.previewIndex < state.filteredVideos.length - 1) openPreviewAt(state.previewIndex + 1);
        });
        els.previewSummaryBtn.addEventListener("click", () => {
            const v = state.previewVideo;
            if (v) {
                closeModal("previewModal");
                openSummaryModal(v);
            }
        });
        els.previewWatchLaterBtn.addEventListener("click", () => {
            const bvid = els.previewModal.dataset.bvid;
            const video =
                state.filteredVideos.find((v) => v.bvid === bvid) ||
                state.batch?.videos?.find((v) => v.bvid === bvid);
            if (video) toggleWatchLater(video);
        });
        els.summaryPreviewBtn.addEventListener("click", () => {
            const v = state.summaryVideo;
            if (v) {
                closeModal("summaryModal");
                openPreviewByVideo(v, 0);
            }
        });

        // Search & Filters
        els.searchInput.addEventListener("input", () => {
            state.search = els.searchInput.value;
            els.searchClearBtn.classList.toggle("hidden", !state.search);
            renderGrid(true);
        });
        els.searchClearBtn.addEventListener("click", () => {
            state.search = "";
            els.searchInput.value = "";
            els.searchClearBtn.classList.add("hidden");
            renderGrid(true);
        });

        els.durationFilter.querySelectorAll(".seg-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                setDurationFilter(btn.dataset.duration);
            });
        });

        if (els.minDurationBtn) {
            els.minDurationBtn.addEventListener("click", () => {
                setDurationFilter("min");
            });
            els.minDurationBtn.addEventListener("keydown", (e) => {
                if (e.target === els.minDurationBtn && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    setDurationFilter("min");
                }
            });
        }

        if (els.minDurationInput) {
            els.minDurationInput.addEventListener("click", (e) => {
                e.stopPropagation();
                if (state.duration !== "min") setDurationFilter("min");
            });
            const onMinDurationUpdate = () => applyMinDurationMinutes(els.minDurationInput.value, true);
            els.minDurationInput.addEventListener("input", onMinDurationUpdate);
            els.minDurationInput.addEventListener("change", onMinDurationUpdate);
        }

        if (els.settingsMinDurationToggle) {
            els.settingsMinDurationToggle.addEventListener("change", () => {
                setDurationFilter(els.settingsMinDurationToggle.value === "on" ? "min" : "all");
            });
        }

        if (els.settingsMinDurationInput) {
            const onSettingsMinUpdate = () => applyMinDurationMinutes(els.settingsMinDurationInput.value, false);
            els.settingsMinDurationInput.addEventListener("input", onSettingsMinUpdate);
            els.settingsMinDurationInput.addEventListener("change", onSettingsMinUpdate);
        }

        const addExemptTag = () => {
            const tag = (els.exemptTagInput?.value || "").trim();
            if (!tag) return;
            if (!state.minDurationExemptTags.includes(tag)) {
                state.minDurationExemptTags.push(tag);
                saveJSON(STORAGE_KEYS.minDurationExemptTags, state.minDurationExemptTags);
                scheduleUserDataSync({ minDurationExemptTags: state.minDurationExemptTags });
                renderExemptTags();
                renderGrid(false);
            }
            els.exemptTagInput.value = "";
        };
        if (els.addExemptTagBtn) els.addExemptTagBtn.addEventListener("click", addExemptTag);
        if (els.exemptTagInput) {
            els.exemptTagInput.addEventListener("keydown", (e) => {
                if (e.key === "Enter") {
                    e.preventDefault();
                    addExemptTag();
                }
            });
        }

        els.hideWatchedChip.addEventListener("click", () => {
            state.hideWatched = !state.hideWatched;
            els.hideWatchedChip.classList.toggle("active", state.hideWatched);
            renderGrid(true);
        });

        els.highLikeChip.addEventListener("click", () => {
            state.highLike = !state.highLike;
            els.highLikeChip.classList.toggle("active", state.highLike);
            renderGrid(true);
        });

        els.sortSelect.addEventListener("change", () => {
            state.sort = els.sortSelect.value;
            renderGrid(true);
        });

        els.densityControl.querySelectorAll(".seg-btn").forEach((btn) => {
            btn.addEventListener("click", () => applyDensity(btn.dataset.density));
        });

        const resetFilters = () => {
            state.search = "";
            state.hideWatched = false;
            state.highLike = false;
            state.sort = "default";
            els.searchInput.value = "";
            els.searchClearBtn.classList.add("hidden");
            els.sortSelect.value = "default";
            els.hideWatchedChip.classList.remove("active");
            els.highLikeChip.classList.remove("active");
            setDurationFilter("all");
        };
        els.resetFiltersBtn.addEventListener("click", resetFilters);
        els.emptyResetBtn.addEventListener("click", resetFilters);

        // Settings actions
        els.pagesPerBatchSelect.addEventListener("change", async () => {
            const pages = Number(els.pagesPerBatchSelect.value);
            const { ok, data } = await apiFetch("/api/settings", {
                method: "POST",
                body: JSON.stringify({ pages_per_batch: pages }),
            });
            if (ok && data.ok) {
                updateStatusUI(data.status);
                showToast(`已设置每批抓取 ${pages} 页（下一批生效）`, "success");
            }
        });

        els.clickModeSelect.addEventListener("change", () => {
            state.clickMode = els.clickModeSelect.value;
            localStorage.setItem(STORAGE_KEYS.clickMode, state.clickMode);
            scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
            showToast(
                state.clickMode === "preview" ? "点击卡片将使用站内弹窗预览" : "点击卡片将在新标签页打开 B 站",
                "info"
            );
        });

        if (els.androidAppOpenSelect) {
            els.androidAppOpenSelect.addEventListener("change", () => {
                state.androidOpenApp = els.androidAppOpenSelect.value;
                localStorage.setItem(STORAGE_KEYS.androidOpenApp, state.androidOpenApp);
                scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
                showToast(
                    state.androidOpenApp === "off"
                        ? "Android 端已设为始终在浏览器打开原视频"
                        : "Android 端点击打开原视频将优先唤起 B 站 App",
                    "info"
                );
            });
        }

        els.storyboardSelect.addEventListener("change", () => {
            state.storyboardEnabled = els.storyboardSelect.value !== "off";
            localStorage.setItem(STORAGE_KEYS.storyboard, state.storyboardEnabled ? "on" : "off");
            scheduleUserDataSync({ prefs: currentPrefsSnapshot() });
            showToast(state.storyboardEnabled ? "已开启封面悬停雪碧图预览" : "已关闭封面悬停雪碧图预览", "info");
        });

        const addKeyword = () => {
            const kw = els.blockKeywordInput.value.trim();
            if (!kw) return;
            if (!state.blockKeywords.includes(kw)) {
                state.blockKeywords.push(kw);
                saveJSON(STORAGE_KEYS.blockKeywords, state.blockKeywords);
                scheduleUserDataSync({ blockKeywords: state.blockKeywords });
                renderBlocklists();
                renderGrid(false);
            }
            els.blockKeywordInput.value = "";
        };
        els.addBlockKeywordBtn.addEventListener("click", addKeyword);
        els.blockKeywordInput.addEventListener("keydown", (e) => {
            if (e.key === "Enter") {
                e.preventDefault();
                addKeyword();
            }
        });

        els.clearWatchedBtn.addEventListener("click", () => {
            state.watched.clear();
            saveJSON(STORAGE_KEYS.watched, []);
            scheduleUserDataSync({ watched: [] });
            updateCacheStats();
            renderGrid(false);
            showToast("已清空本地已看记录", "info");
        });

        els.resetSeenBtn.addEventListener("click", async () => {
            const { ok, data } = await apiFetch("/api/settings", {
                method: "POST",
                body: JSON.stringify({ reset_seen: true }),
            });
            if (ok && data.ok) {
                updateStatusUI(data.status);
                showToast("已重置后端去重缓存", "success");
            }
        });

        // Global Keyboard Shortcuts
        document.addEventListener("keydown", (e) => {
            const activeTag = (document.activeElement?.tagName || "").toLowerCase();
            const isTyping = activeTag === "input" || activeTag === "textarea" || activeTag === "select";

            // Esc closes modals/drawers or blurs search
            if (e.key === "Escape") {
                const anyOpen = document.querySelector(".modal-backdrop:not(.hidden), .drawer:not(.hidden)");
                if (anyOpen) {
                    e.preventDefault();
                    closeAllOverlays();
                    return;
                }
                if (isTyping) {
                    document.activeElement.blur();
                    return;
                }
            }

            // Alt+M: Next batch (always works, preserves original muscle memory!)
            if (e.altKey && (e.key.toLowerCase() === "m" || e.code === "KeyM")) {
                e.preventDefault();
                closeAllOverlays();
                switchToNextBatch();
                return;
            }

            // Alt+B: Prev batch
            if (e.altKey && (e.key.toLowerCase() === "b" || e.code === "KeyB")) {
                e.preventDefault();
                closeAllOverlays();
                switchToPrevBatch();
                return;
            }

            if (isTyping) return;

            // Preview modal arrow nav
            if (!els.previewModal.classList.contains("hidden")) {
                if (e.key === "ArrowLeft" && state.previewIndex > 0) {
                    e.preventDefault();
                    openPreviewAt(state.previewIndex - 1);
                } else if (e.key === "ArrowRight" && state.previewIndex < state.filteredVideos.length - 1) {
                    e.preventDefault();
                    openPreviewAt(state.previewIndex + 1);
                }
                return;
            }

            // Ignore grid shortcuts while other modals/drawers are open
            if (document.querySelector(".modal-backdrop:not(.hidden), .drawer:not(.hidden)")) {
                return;
            }

            if (e.key === "/") {
                e.preventDefault();
                els.searchInput.focus();
                els.searchInput.select();
                return;
            }
            if (e.key === "?") {
                e.preventDefault();
                openModal("helpModal");
                return;
            }
            if (e.key === "[") {
                e.preventDefault();
                switchToPrevBatch();
                return;
            }
            if (!e.ctrlKey && !e.metaKey && !e.altKey && (e.key === "r" || e.key === "R")) {
                e.preventDefault();
                openRemoteModal();
                return;
            }
            if (!e.ctrlKey && !e.metaKey && !e.altKey && ["1", "2", "3", "4", "5"].includes(e.key)) {
                e.preventDefault();
                switchChannel(CHANNEL_LIST[Number(e.key) - 1]);
                return;
            }

            if (state.filteredVideos.length === 0) return;

            switch (e.key) {
                case "ArrowUp":
                    e.preventDefault();
                    moveSelection(-getGridColumns());
                    break;
                case "ArrowDown":
                    e.preventDefault();
                    moveSelection(getGridColumns());
                    break;
                case "ArrowLeft":
                    e.preventDefault();
                    moveSelection(-1);
                    break;
                case "ArrowRight":
                    e.preventDefault();
                    moveSelection(1);
                    break;
                case "Enter":
                    if (state.focusedIndex >= 0) {
                        e.preventDefault();
                        openVideoExternal(state.filteredVideos[state.focusedIndex]);
                    }
                    break;
                case " ":
                    if (
                        state.focusedIndex >= 0 &&
                        (document.activeElement === document.body ||
                            Boolean(document.activeElement?.closest("#videoGrid")))
                    ) {
                        e.preventDefault();
                        openPreviewAt(state.focusedIndex);
                    }
                    break;
                case "p":
                case "P":
                    if (state.focusedIndex >= 0) {
                        e.preventDefault();
                        openPreviewAt(state.focusedIndex);
                    }
                    break;
                case "i":
                case "I":
                    if (state.focusedIndex >= 0) {
                        e.preventDefault();
                        openSummaryModal(state.filteredVideos[state.focusedIndex]);
                    }
                    break;
                case "s":
                case "S":
                    if (state.focusedIndex >= 0) {
                        e.preventDefault();
                        toggleWatchLater(state.filteredVideos[state.focusedIndex]);
                    }
                    break;
                case "x":
                case "X":
                    if (state.focusedIndex >= 0) {
                        e.preventDefault();
                        hideVideo(state.filteredVideos[state.focusedIndex]);
                    }
                    break;
            }
        });
    }

    // ==================== Init ====================
    function init() {
        applyTheme(state.theme, false);
        applyDensity(state.density, false);
        if (els.minDurationInput) els.minDurationInput.value = String(state.minDurationMinutes);
        updateWatchLaterUI();
        renderBlocklists();
        renderExemptTags();
        bindEvents();
        syncMinDurationControls();
        hydrateUserDataFromServer();
        connectRemoteStream();
        loadCurrentBatch();

        // Gently keep preload status badge updated every 4 seconds
        state.statusTimer = setInterval(pollBackgroundStatus, 4000);
    }

    document.addEventListener("DOMContentLoaded", init);
})();
