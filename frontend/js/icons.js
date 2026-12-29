/**
 * ArtisanOS — Heritage Line Icons & Brand Mark Enhancer
 * Upgrades sidebar/brand symbols to crisp, minimal 1.75px hairline SVG icons
 * matching the Warm Heritage Craft design system (zero emoji clutter).
 */
(function () {
    const ICONS = {
        dashboard: '<svg class="icon" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>',
        orders: '<svg class="icon" viewBox="0 0 24 24"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>',
        products: '<svg class="icon" viewBox="0 0 24 24"><path d="M20.38 3.46 16 2a4 4 0 0 1-8 0L3.62 3.46a2 2 0 0 0-1.34 2.23l.58 3.47a1 1 0 0 0 .99.84H6v10c0 1.1.9 2 2 2h8a2 2 0 0 0 2-2V10h2.15a1 1 0 0 0 .99-.84l.58-3.47a2 2 0 0 0-1.34-2.23Z"/></svg>',
        inventory: '<svg class="icon" viewBox="0 0 24 24"><path d="M12 2 2 7l10 5 10-5-10-5Z"/><path d="m2 17 10 5 10-5"/><path d="m2 12 10 5 10-5"/></svg>',
        production: '<svg class="icon" viewBox="0 0 24 24"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76Z"/></svg>',
        deliveries: '<svg class="icon" viewBox="0 0 24 24"><path d="M14 18V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v11a1 1 0 0 0 1 1h2"/><path d="M15 18H9"/><path d="M19 18h2a1 1 0 0 0 1-1v-3.65a1 1 0 0 0-.22-.624l-3.48-4.35A1 1 0 0 0 17.52 8H14"/><circle cx="17" cy="18" r="2"/><circle cx="7" cy="18" r="2"/></svg>',
        customers: '<svg class="icon" viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
        analytics: '<svg class="icon" viewBox="0 0 24 24"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg>',
        logout: '<svg class="icon" viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" x2="9" y1="12" y2="12"/></svg>'
    };

    const HREF_MAP = {
        "dashboard-owner.html": ICONS.dashboard,
        "order.html": ICONS.orders,
        "products.html": ICONS.products,
        "inventory.html": ICONS.inventory,
        "production.html": ICONS.production,
        "deliveries.html": ICONS.deliveries,
        "customers.html": ICONS.customers,
        "analytics.html": ICONS.analytics
    };

    function applyIcons() {
        // Unified Sanand Kolhapuri Footwear logo in light headers across Owner & Delivery dashboards
        document.querySelectorAll(".brand-wrapper").forEach((wrapper) => {
            if (wrapper.querySelector('img[src*="logo-sanand"]')) return;
            const subtitle = wrapper.querySelector(".brand-subtitle")?.textContent?.trim() || "Workshop Control Center";
            const link = document.createElement("a");
            link.href = "index.html";
            link.style.cssText = "display:flex; align-items:center; gap:12px; text-decoration:none; color:inherit;";
            const img = document.createElement("img");
            img.src = "assets/logo-sanand.svg";
            img.alt = "Sanand Kolhapuri Footwear";
            img.style.cssText = "height:44px; width:auto; display:block;";
            const sub = document.createElement("span");
            sub.className = "brand-subtitle";
            sub.style.cssText = "border-left:1px solid var(--border-card); padding-left:12px;";
            sub.textContent = subtitle;
            link.appendChild(img);
            link.appendChild(sub);
            wrapper.replaceChildren(link);
        });

        // Inject favicon & theme-color automatically on pages that don't specify one
        if (!document.querySelector('link[rel="icon"]')) {
            const fav = document.createElement("link");
            fav.rel = "icon";
            fav.type = "image/svg+xml";
            fav.href = "assets/logo-sanand-icon.svg";
            document.head.appendChild(fav);
        }
        if (!document.querySelector('meta[name="theme-color"]')) {
            const tc = document.createElement("meta");
            tc.name = "theme-color";
            tc.content = "#30231D";
            document.head.appendChild(tc);
        }

        // Sidebar links
        document.querySelectorAll("nav a").forEach((a) => {
            const href = (a.getAttribute("href") || "").trim();
            const span = a.querySelector("span:first-child");
            if (!span) return;
            if (HREF_MAP[href]) {
                span.innerHTML = HREF_MAP[href];
                span.classList.add("nav-icon");
            } else if ((a.getAttribute("onclick") || "").includes("logout")) {
                span.innerHTML = ICONS.logout;
                span.classList.add("nav-icon");
                a.style.color = "#E4B1AA";
            }
        });

        setupMobileDrawer();
    }

    function setupMobileDrawer() {
        const nav = document.querySelector(".layout > nav");
        const header = document.querySelector("header");
        if (!nav || !header || document.querySelector(".mobile-menu-btn")) return;

        // Hamburger trigger inside header
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "mobile-menu-btn";
        btn.setAttribute("aria-label", "Open navigation menu");
        btn.setAttribute("aria-expanded", "false");
        btn.innerHTML = '<svg class="icon" style="width:20px;height:20px;" viewBox="0 0 24 24"><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>';
        header.insertBefore(btn, header.firstChild);

        // Backdrop overlay
        const backdrop = document.createElement("div");
        backdrop.className = "nav-backdrop";
        document.body.appendChild(backdrop);

        // Drawer header inside nav (mobile only via CSS)
        const drawerHead = document.createElement("div");
        drawerHead.className = "nav-drawer-head";
        drawerHead.innerHTML = '<span>Workshop Menu</span><button type="button" class="nav-drawer-close" aria-label="Close navigation menu">&times;</button>';
        nav.insertBefore(drawerHead, nav.firstChild);

        const setOpen = (open) => {
            nav.classList.toggle("is-open", open);
            backdrop.classList.toggle("open", open);
            btn.setAttribute("aria-expanded", open ? "true" : "false");
            document.body.style.overflow = open ? "hidden" : "";
        };

        btn.addEventListener("click", () => setOpen(!nav.classList.contains("is-open")));
        backdrop.addEventListener("click", () => setOpen(false));
        drawerHead.querySelector(".nav-drawer-close").addEventListener("click", () => setOpen(false));
        nav.querySelectorAll("a").forEach((a) => a.addEventListener("click", () => setOpen(false)));
        document.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && nav.classList.contains("is-open")) setOpen(false);
        });
        window.addEventListener("resize", () => {
            if (window.innerWidth > 900 && nav.classList.contains("is-open")) setOpen(false);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", applyIcons);
    } else {
        applyIcons();
    }
})();
