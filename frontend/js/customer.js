/**
 * ArtisanOS — Customer Portal Controller
 * Catalog, Wishlist, Verified Reviews, Cart & Razorpay/COD Checkout,
 * Live Tracking, Order Filters, Reorder, Cancel Pending, Receipts & Payments.
 */

let allProducts = [];
let allOrders = [];
let wishlistItems = [];
let wishlistProductIds = new Set();
let productRatings = {};
let cart = [];
let activeCategory = "all";
let activeOrderFilter = "all";
let currentCheckoutIdemKey = null;
let publicConfig = { payment_mode: "sandbox", cod_enabled: true, razorpay_enabled: false, shipping_fee: 0, free_shipping_threshold: 0 };
let pendingSandboxCheckout = null;
let activeReviewProductId = null;
let activeReviewRating = 5;
const selectedSizes = {};
const wishlistSizes = {};
let isSubmittingOrder = false;

function generateIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return `chk_${window.crypto.randomUUID()}`;
    }
    return `chk_${Date.now()}_${Math.random().toString(36).slice(2, 12)}`;
}

function persistCart() {
    if (window.CartStore) CartStore.write(cart);
}

function showCheckoutModalAlert(msg, type = "error") {
    const box = document.getElementById("checkoutModalAlert");
    if (!box) {
        showCustomerAlert(msg, type);
        return;
    }
    if (!msg) {
        box.style.display = "none";
        box.textContent = "";
        return;
    }
    box.className = `alert-box alert-${type}`;
    box.textContent = String(msg);
    box.style.display = "flex";
}

function computeShippingFee(subtotal) {
    const fee = Math.max(0, Number(publicConfig.shipping_fee || 0));
    if (!fee || subtotal <= 0) return 0;
    const threshold = Number(publicConfig.free_shipping_threshold || 0);
    if (threshold > 0 && subtotal >= threshold) return 0;
    return fee;
}

async function initCustomerDashboard() {
    cart = [];

    const user = Auth.getUser();
    if (user) {
        const welcomeEl = document.getElementById("custWelcomeGreeting");
        if (welcomeEl) welcomeEl.textContent = `Namaste, ${user.name}`;
        const phoneInput = document.getElementById("checkoutPhone");
        if (phoneInput && user.phone) phoneInput.value = user.phone;
        const nameInput = document.getElementById("checkoutName");
        if (nameInput) nameInput.value = user.name || "";
        const emailInput = document.getElementById("checkoutEmail");
        if (emailInput) emailInput.value = user.email || "";
    }

    try {
        publicConfig = await API.getPublicConfig();
    } catch (e) {
        console.warn("Could not load public config:", e);
    }
    applyPaymentMethodConfig();

    await Promise.all([
        loadCustomerStats(),
        loadWishlist(),
        loadCustomerProducts(),
        loadCustomerOrders(),
        loadCustomerPayments(),
        loadCustomerProfileData()
    ]);
    restorePersistentCart();
    updateCartUI();

    // Live order sync every 10s when tab is visible
    setInterval(async () => {
        if (document.visibilityState === "visible") {
            await loadCustomerStats();
            await loadCustomerOrders();
        }
    }, 10000);

    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
            closeCartModal();
            closeOrderConfirmModal();
            closeOrderDetailModal();
            closeReceiptModal();
            closeReviewModal();
            closeCustSizeChart();
        }
    });
}

function restorePersistentCart() {
    try {
        const user = Auth.getUser();
        let rawList = (user && user.id && window.CartStore)
            ? CartStore.mergeGuestIntoUser(user.id)
            : (window.CartStore ? CartStore.read() : []);
        const pendingRaw = sessionStorage.getItem("artisanos_pending_item");
        let shouldOpenCart = sessionStorage.getItem("sanand_open_cart") === "1";
        sessionStorage.removeItem("sanand_open_cart");
        if (pendingRaw) {
            sessionStorage.removeItem("artisanos_pending_item");
            const pending = JSON.parse(pendingRaw);
            if (pending && pending.productId) {
                rawList.push(pending);
                if (pending.buyNow) shouldOpenCart = true;
            }
        }

        // Revalidate every item against authoritative backend catalog (active status, price, MRP, stock, valid sizes)
        cart = [];
        let skippedCount = 0;
        let adjustedCount = 0;
        rawList.forEach(item => {
            const liveProd = allProducts.find(p => p.id === Number(item.productId));
            if (!liveProd || liveProd.stock <= 0) {
                skippedCount += 1;
                return;
            }
            const validSizes = String(liveProd.available_sizes || "").split(",").map(s => s.trim()).filter(Boolean);
            const sizeStr = String(item.size || "").trim();
            if (!sizeStr || (validSizes.length && !validSizes.includes(sizeStr))) {
                skippedCount += 1;
                return;
            }
            const requestedQty = Math.max(1, parseInt(item.quantity, 10) || 1);
            const qty = Math.min(liveProd.stock, requestedQty);
            if (qty < requestedQty) adjustedCount += 1;
            const specStr = String(item.customSpec || "").trim();
            const existing = cart.find(i => i.productId === liveProd.id && i.size === sizeStr && (i.customSpec || "") === specStr);
            if (existing) {
                const next = Math.min(liveProd.stock, existing.quantity + qty);
                if (next < existing.quantity + qty) adjustedCount += 1;
                existing.quantity = next;
            } else {
                cart.push({
                    productId: liveProd.id,
                    productName: liveProd.name,
                    imageUrl: liveProd.image_url || "assets/classic-kolhapuri.jpg",
                    size: sizeStr,
                    price: Number(liveProd.price),
                    mrp: liveProd.mrp ? Number(liveProd.mrp) : null,
                    quantity: qty,
                    maxStock: liveProd.stock,
                    customColors: item.customColors || null,
                    customSpec: specStr
                });
            }
        });
        persistCart();
        if (skippedCount > 0 || adjustedCount > 0) {
            const parts = [];
            if (skippedCount > 0) parts.push(`${skippedCount} unavailable item(s) removed`);
            if (adjustedCount > 0) parts.push(`${adjustedCount} item quantity adjusted to live stock`);
            showCustomerAlert(`Cart updated from live workshop stock: ${parts.join(", ")}.`, "info");
        }
        if (shouldOpenCart && cart.length > 0) {
            openCartModal();
        }
    } catch (e) {
        console.warn("Cart restore skipped:", e);
    }
}

function applyPaymentMethodConfig() {
    const hint = document.getElementById("paymentModeHint");
    const onlineRadio = document.getElementById("payOptOnline");
    const codRadio = document.getElementById("payOptCod");
    const codWrap = document.getElementById("payOptCodWrap");
    const onlineWrap = document.getElementById("payOptOnlineWrap");

    if (codWrap) codWrap.style.display = publicConfig.cod_enabled ? "flex" : "none";
    if (publicConfig.payment_mode === "disabled") {
        if (onlineWrap) onlineWrap.style.display = "none";
        if (codRadio && publicConfig.cod_enabled) codRadio.checked = true;
        if (hint) hint.textContent = "Online payment gateway is being configured. Cash on Delivery is available.";
    } else if (publicConfig.payment_mode === "sandbox") {
        if (hint) hint.textContent = "Online payment is in Sandbox Test mode (no real money charged until Razorpay live keys are added).";
    } else {
        if (hint) hint.textContent = "Secured by Razorpay — UPI, Cards, Netbanking & Wallets supported.";
    }

    const syncHighlight = () => {
        if (onlineWrap) {
            onlineWrap.style.borderColor = onlineRadio?.checked ? "var(--primary)" : "var(--border-strong)";
            onlineWrap.style.background = onlineRadio?.checked ? "var(--primary-light)" : "#FFFFFF";
        }
        if (codWrap) {
            codWrap.style.borderColor = codRadio?.checked ? "var(--primary)" : "var(--border-strong)";
            codWrap.style.background = codRadio?.checked ? "var(--primary-light)" : "#FFFFFF";
        }
    };
    if (onlineRadio) onlineRadio.onchange = syncHighlight;
    if (codRadio) codRadio.onchange = syncHighlight;
}

async function loadCustomerStats() {
    try {
        const data = await API.getCustomerDashboard();
        const el = (id) => document.getElementById(id);
        if (el("custActiveOrdersCount")) el("custActiveOrdersCount").textContent = data.active_orders_count;
        if (el("custDeliveredCount")) el("custDeliveredCount").textContent = data.delivered_orders_count;
        if (el("myOrdersTabCount")) el("myOrdersTabCount").textContent = data.total_orders_count;
    } catch (err) {
        console.error("Error loading customer stats:", err);
    }
}

async function loadCustomerProducts() {
    try {
        allProducts = await API.getCustomerProducts();
        // Fetch live ratings in parallel (best-effort)
        await Promise.all(allProducts.map(async (p) => {
            try {
                const r = await API.getProductReviews(p.id);
                productRatings[p.id] = { avg: r.average_rating, count: r.review_count };
            } catch (_) {
                productRatings[p.id] = { avg: 0, count: 0 };
            }
        }));
        filterCatalog();
    } catch (err) {
        console.error("Error loading products:", err);
    }
}

async function loadWishlist() {
    try {
        wishlistItems = await API.getWishlist();
        wishlistProductIds = new Set(wishlistItems.map(w => w.product_id));
        const el = (id) => document.getElementById(id);
        if (el("custWishlistCount")) el("custWishlistCount").textContent = wishlistItems.length;
        if (el("wishlistTabCount")) el("wishlistTabCount").textContent = wishlistItems.length;
        renderWishlist();
    } catch (err) {
        console.warn("Could not load wishlist:", err);
    }
}

async function toggleWishlist(productId) {
    try {
        if (wishlistProductIds.has(productId)) {
            await API.removeFromWishlist(productId);
            showCustomerAlert("Removed from wishlist.", "info");
        } else {
            await API.addToWishlist(productId);
            showCustomerAlert("Saved to your wishlist.", "success");
        }
        await loadWishlist();
        filterCatalog();
    } catch (err) {
        showCustomerAlert(err.message || "Could not update wishlist.", "error");
    }
}

function renderWishlist() {
    const grid = document.getElementById("wishlistGrid");
    if (!grid) return;
    if (!wishlistItems.length) {
        grid.innerHTML = `<div style="grid-column:1/-1;" class="empty-state">No saved pairs yet. Tap the heart icon on any chappal to save it here.</div>`;
        return;
    }

    grid.innerHTML = wishlistItems.map(p => {
        const sizes = (p.available_sizes || "7,8,9,10").split(",").map(s => s.trim()).filter(Boolean);
        if (!wishlistSizes[p.product_id]) wishlistSizes[p.product_id] = sizes[0] || "8";
        return `
            <article class="chappal-card">
                <div class="chappal-img-box">
                    <img src="${p.image_url || 'assets/classic-kolhapuri.jpg'}" alt="${escapeHtml(p.name)}" loading="lazy">
                    <button type="button" class="wish-btn saved" aria-label="Remove ${escapeHtml(p.name)} from wishlist" title="Remove from wishlist" onclick="toggleWishlist(${p.product_id})">♥</button>
                </div>
                <div class="chappal-body">
                    <div class="cust-card-cat">${escapeHtml(p.category)}</div>
                    <h3 class="chappal-title">${escapeHtml(p.name)}</h3>
                    <div class="chappal-material">${escapeHtml(p.material)}</div>
                    <div class="chappal-meta">
                        <span class="chappal-price">₹${Number(p.price).toLocaleString("en-IN")}</span>
                        <span class="chappal-stock" style="${p.stock > 0 ? '' : 'color:var(--status-canc-text);'}">${p.stock > 0 ? `${p.stock} in stock` : 'Sold out'}</span>
                    </div>
                    <div class="size-selector" id="wishSize_${p.product_id}">
                        ${sizes.map(s => `
                            <button type="button" class="size-pill ${wishlistSizes[p.product_id] === s ? 'selected' : ''}" onclick="selectWishlistSize(${p.product_id}, '${s}', this)">${s}</button>
                        `).join("")}
                    </div>
                    <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:auto;">
                        <button type="button" class="btn btn-secondary btn-xs" onclick="toggleWishlist(${p.product_id})">Remove</button>
                        <button type="button" class="btn btn-dark btn-xs" ${p.stock <= 0 ? 'disabled' : ''} onclick="moveWishlistToCart(${p.product_id})">Move to Cart</button>
                    </div>
                </div>
            </article>
        `;
    }).join("");
}

function selectWishlistSize(productId, size, el) {
    wishlistSizes[productId] = size;
    const wrap = document.getElementById(`wishSize_${productId}`);
    if (wrap) wrap.querySelectorAll(".size-pill").forEach(b => b.classList.remove("selected"));
    el.classList.add("selected");
}

function moveWishlistToCart(productId) {
    const prod = allProducts.find(p => p.id === productId);
    if (!prod || prod.stock <= 0) {
        showCustomerAlert("This pair is currently out of stock.", "error");
        return;
    }
    selectedSizes[productId] = wishlistSizes[productId] || "8";
    addToCart(productId);
    switchCustomerTab("browse");
}

function renderCatalog(products) {
    const grid = document.getElementById("catalogGrid");
    if (!grid) return;

    grid.innerHTML = "";
    if (!products.length) {
        grid.innerHTML = `<div style="grid-column:1/-1;" class="empty-state">No Kolhapuri chappals match your filter.</div>`;
        return;
    }

    products.forEach(p => {
        const card = document.createElement("article");
        card.className = "chappal-card";
        const sizes = (p.available_sizes || "7,8,9,10").split(",").map(s => s.trim()).filter(Boolean);
        if (!selectedSizes[p.id]) selectedSizes[p.id] = sizes[0] || "8";
        const imgUrl = p.image_url || "assets/classic-kolhapuri.jpg";
        const isSaved = wishlistProductIds.has(p.id);
        const ratingInfo = productRatings[p.id];
        const ratingHtml = ratingInfo && ratingInfo.count > 0
            ? `<span class="rating-inline">★ ${ratingInfo.avg} (${ratingInfo.count})</span>`
            : "";

        card.innerHTML = `
            <div class="chappal-img-box">
                <img src="${imgUrl}" alt="${escapeHtml(p.name)}" loading="lazy">
                <button type="button" class="wish-btn ${isSaved ? 'saved' : ''}" aria-label="${isSaved ? 'Remove from wishlist' : 'Save to wishlist'}: ${escapeHtml(p.name)}" aria-pressed="${isSaved ? 'true' : 'false'}" title="${isSaved ? 'Remove from wishlist' : 'Save to wishlist'}" onclick="toggleWishlist(${p.id})">${isSaved ? '♥' : '♡'}</button>
            </div>
            <div class="chappal-body">
                <div class="cust-card-cat">${escapeHtml(p.category)}</div>
                <div style="display:flex; align-items:baseline; gap:8px;">
                    <h3 class="chappal-title">${escapeHtml(p.name)}</h3>
                    ${ratingHtml}
                </div>
                <div class="chappal-material">${escapeHtml(p.material)}</div>
                <p class="chappal-desc">${escapeHtml(p.description || "Authentic handcrafted Kolhapuri chappal.")}${(p.name || "").toLowerCase().includes("open toe") ? " Contemporary braided cross-strap silhouette." : ""}</p>
                <div class="chappal-meta">
                    <span>
                        <span class="chappal-price">₹${Number(p.price).toLocaleString("en-IN")}</span>
                        ${p.mrp && p.mrp > p.price ? `<small style="text-decoration:line-through; color:var(--text-muted); margin-left:4px;">₹${Number(p.mrp).toLocaleString("en-IN")}</small> <small style="color:var(--status-comp-text); font-weight:700;">${Math.round(((p.mrp - p.price) / p.mrp) * 100)}% off</small>` : ""}
                    </span>
                    <span class="chappal-stock" style="${p.stock > 0 ? '' : 'color:var(--status-canc-text);'}">${p.stock > 0 ? `${p.stock} in stock` : 'Out of stock'}</span>
                </div>
                <div style="display:flex; justify-content:space-between; align-items:center; font-size:11.5px; font-weight:600; color:var(--text-muted); margin-bottom:6px;">
                    <span>Size (UK/IND)</span>
                    <button type="button" class="cust-size-guide-btn" onclick="openCustSizeChart()">Size Guide</button>
                </div>
                <div class="size-selector" id="sizeSelector_${p.id}">
                    ${sizes.map(s => `
                        <button type="button" class="size-pill ${selectedSizes[p.id] === s ? 'selected' : ''}" onclick="selectSizeForProduct(${p.id}, '${s}', this)">${s}</button>
                    `).join("")}
                </div>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:auto;">
                    <a href="product.html?id=${p.id}" class="btn btn-secondary" style="font-size:12.5px; padding:8px;">Details</a>
                    <button type="button" class="btn btn-dark" style="font-size:12.5px; padding:8px;" ${p.stock <= 0 ? 'disabled' : ''} onclick="addToCart(${p.id})">
                        ${p.stock > 0 ? 'Add to Cart' : 'Sold Out'}
                    </button>
                </div>
            </div>
        `;
        grid.appendChild(card);
    });
}

function selectSizeForProduct(productId, size, pillElem) {
    selectedSizes[productId] = size;
    const parent = document.getElementById(`sizeSelector_${productId}`);
    if (parent) {
        parent.querySelectorAll(".size-pill").forEach(p => p.classList.remove("selected"));
        pillElem.classList.add("selected");
    }
}

function filterCatalog() {
    const query = (document.getElementById("custSearchInput")?.value || "").trim().toLowerCase();
    let filtered = allProducts;
    if (activeCategory !== "all") filtered = filtered.filter(p => p.category === activeCategory);
    if (query) filtered = filtered.filter(p => p.name.toLowerCase().includes(query) || (p.design || "").toLowerCase().includes(query) || (p.material || "").toLowerCase().includes(query));
    renderCatalog(filtered);
}

function setCategoryFilter(category, buttonElem) {
    activeCategory = category;
    document.querySelectorAll("#tabBrowseContent .filter-pill").forEach(b => b.classList.remove("active"));
    if (buttonElem) buttonElem.classList.add("active");
    filterCatalog();
}

// --- Cart ---
function addToCart(productId) {
    const product = allProducts.find(p => p.id === productId);
    if (!product || product.stock <= 0) {
        showCustomerAlert("This pair is currently out of stock.", "error");
        return;
    }

    const size = selectedSizes[productId] || "";
    const validSizes = String(product.available_sizes || "").split(",").map(s => s.trim()).filter(Boolean);
    if (!size || (validSizes.length && !validSizes.includes(String(size)))) {
        showCustomerAlert("Please select a valid UK size before adding to cart.", "error");
        return;
    }

    currentCheckoutIdemKey = null;
    const existing = cart.find(item => item.productId === productId && item.size === String(size) && !(item.customSpec || ""));
    if (existing) {
        if (existing.quantity >= product.stock) {
            showCustomerAlert(`Only ${product.stock} pairs available in stock.`, "info");
            return;
        }
        existing.quantity += 1;
    } else {
        cart.push({
            productId: product.id,
            productName: product.name,
            imageUrl: product.image_url || "assets/classic-kolhapuri.jpg",
            size: String(size),
            price: Number(product.price),
            mrp: product.mrp ? Number(product.mrp) : null,
            quantity: 1,
            maxStock: product.stock,
            customSpec: ""
        });
    }
    updateCartUI();
    showCustomerAlert(`Added "${product.name}" (UK ${size}) to cart.`, "success");
}

function reorderItem(orderId) {
    const ord = allOrders.find(o => o.id === orderId);
    if (!ord) return;
    const prod = allProducts.find(p => (ord.product_id && p.id === ord.product_id) || p.name.toLowerCase() === (ord.product_name || "").toLowerCase());
    if (!prod) {
        showCustomerAlert("This design is no longer in the catalog.", "error");
        return;
    }
    if (prod.stock <= 0) {
        showCustomerAlert(`"${prod.name}" is currently out of stock.`, "error");
        return;
    }
    const qty = Math.min(prod.stock, ord.quantity || 1);
    const existing = cart.find(item => item.productId === prod.id && item.size === String(ord.size) && !(item.customSpec || ""));
    if (existing) {
        existing.quantity = Math.min(prod.stock, existing.quantity + qty);
    } else {
        cart.push({
            productId: prod.id,
            productName: prod.name,
            size: String(ord.size),
            price: prod.price,
            quantity: qty,
            maxStock: prod.stock,
            customSpec: ""
        });
    }
    updateCartUI();
    openCartModal();
    showCustomerAlert(`"${prod.name}" (Size ${ord.size}, Qty ${qty}) added to cart.`, "success");
}

function updateCartUI() {
    const totalItems = cart.reduce((s, i) => s + i.quantity, 0);
    const subtotal = cart.reduce((s, i) => s + Number(i.price) * i.quantity, 0);
    const discount = cart.reduce((s, i) => {
        const mrp = Number(i.mrp || 0);
        const price = Number(i.price || 0);
        return mrp > price ? s + (mrp - price) * i.quantity : s;
    }, 0);
    const shipping = computeShippingFee(subtotal);
    const grandTotal = subtotal + shipping;
    const el = (id) => document.getElementById(id);
    if (el("cartCountBtn")) el("cartCountBtn").textContent = totalItems;
    if (el("custCartItemsCount")) el("custCartItemsCount").textContent = totalItems;
    if (el("floatingCartBadge")) el("floatingCartBadge").textContent = totalItems;
    if (el("floatingCartTotal")) el("floatingCartTotal").textContent = `₹${grandTotal.toLocaleString("en-IN")}`;
    if (el("cartModalSubtotal")) el("cartModalSubtotal").textContent = `₹${subtotal.toLocaleString("en-IN")}`;
    if (el("cartModalDiscountRow")) el("cartModalDiscountRow").style.display = discount > 0 ? "flex" : "none";
    if (el("cartModalDiscount")) el("cartModalDiscount").textContent = `-₹${discount.toLocaleString("en-IN")}`;
    if (el("cartModalShipping")) el("cartModalShipping").textContent = shipping > 0 ? `₹${shipping.toLocaleString("en-IN")}` : "Free";
    if (el("cartModalGrandTotal")) el("cartModalGrandTotal").textContent = `₹${grandTotal.toLocaleString("en-IN")}`;
    if (el("floatingCartBar")) el("floatingCartBar").style.display = totalItems > 0 ? "flex" : "none";
    if (el("checkoutDetailsWrap")) el("checkoutDetailsWrap").style.display = totalItems > 0 ? "block" : "none";
    persistCart();
    renderCartModalItems();
}

function renderCartModalItems() {
    const container = document.getElementById("cartItemsContainer");
    if (!container) return;
    if (!cart.length) {
        container.innerHTML = `
            <div class="empty-state" style="padding:36px 20px;">
                <p style="font-family:var(--font-display); font-size:22px; color:var(--espresso); margin:0 0 6px 0;">Your Cart Is Empty</p>
                <p style="font-size:13.5px; color:var(--text-muted); margin:0 0 18px 0;">Explore our handcrafted Kolhapuri chappals and choose your UK size to get started.</p>
                <button type="button" class="btn btn-dark" onclick="closeCartModal(); switchCustomerTab('browse');">Browse Chappals</button>
            </div>
        `;
        return;
    }
    container.innerHTML = cart.map((item, idx) => {
        const imgUrl = item.imageUrl || (allProducts.find(p => p.id === item.productId)?.image_url) || "assets/classic-kolhapuri.jpg";
        const swatchParts = item.customColors
            ? [
                item.customColors.sole ? { label: "Sole", hex: item.customColors.sole } : null,
                item.customColors.patta ? { label: "Patta", hex: item.customColors.patta } : null,
                item.customColors.stitch ? { label: "Stitch", hex: item.customColors.stitch } : null
              ].filter(Boolean)
            : [];
        const swatchDots = swatchParts.length
            ? `<span style="display:inline-flex; gap:3px; vertical-align:middle; margin-right:5px;">
                ${swatchParts.map(pt => `<span style="width:10px; height:10px; border-radius:50%; background:${escapeHtml(pt.hex)}; border:1px solid var(--espresso); display:inline-block;" title="${escapeHtml(pt.label)}: ${escapeHtml(pt.hex)}"></span>`).join("")}
               </span>`
            : "";
        const customHtml = item.customSpec
            ? `<div style="font-size:11px; color:var(--text-secondary); background:var(--linen-soft); border:1px solid var(--border-card); border-radius:4px; padding:4px 8px; margin-top:4px; max-width:320px;">${swatchDots}${escapeHtml(item.customSpec)}</div>`
            : "";
        const mrpHtml = item.mrp && item.mrp > item.price
            ? ` <small style="text-decoration:line-through; color:var(--text-muted);">₹${Number(item.mrp).toLocaleString("en-IN")}</small>`
            : "";
        return `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; padding:12px 0; border-bottom:1px solid var(--border-color); flex-wrap:wrap;">
            <div style="display:flex; align-items:center; gap:12px; flex:1; min-width:210px;">
                <img src="${escapeHtml(imgUrl)}" alt="${escapeHtml(item.productName)}" style="width:68px; height:52px; object-fit:cover; border-radius:4px; border:1px solid var(--border-color); flex-shrink:0;">
                <div>
                    <strong style="color:var(--espresso); font-size:14px;">${escapeHtml(item.productName)}</strong>
                    <div style="font-size:12px; color:var(--text-muted);">UK ${escapeHtml(item.size)} &middot; ₹${Number(item.price).toLocaleString("en-IN")} each${mrpHtml}</div>
                    ${customHtml}
                </div>
            </div>
            <div style="display:flex; align-items:center; gap:8px;">
                <button type="button" class="btn-action" aria-label="Decrease quantity of ${escapeHtml(item.productName)}" onclick="changeCartQty(${idx}, -1)">−</button>
                <span style="font-weight:700; min-width:22px; text-align:center;">${item.quantity}</span>
                <button type="button" class="btn-action" aria-label="Increase quantity of ${escapeHtml(item.productName)}" onclick="changeCartQty(${idx}, 1)">+</button>
                <span style="font-weight:700; min-width:70px; text-align:right; color:var(--espresso);">₹${Number(item.price * item.quantity).toLocaleString("en-IN")}</span>
                <button type="button" class="cart-remove-btn" aria-label="Remove ${escapeHtml(item.productName)}" title="Remove" onclick="removeCartItem(${idx})">&times;</button>
            </div>
        </div>`;
    }).join("");
}

function changeCartQty(index, delta) {
    if (!cart[index]) return;
    currentCheckoutIdemKey = null;
    const next = cart[index].quantity + delta;
    if (next <= 0) {
        cart.splice(index, 1);
    } else if (next <= cart[index].maxStock) {
        cart[index].quantity = next;
    } else {
        showCustomerAlert(`Only ${cart[index].maxStock} pairs available in stock.`, "info");
    }
    updateCartUI();
}

function removeCartItem(index) {
    currentCheckoutIdemKey = null;
    cart.splice(index, 1);
    updateCartUI();
}
function openCartModal() {
    showCheckoutModalAlert("");
    if (!currentCheckoutIdemKey) currentCheckoutIdemKey = generateIdempotencyKey();
    const m = document.getElementById("cartModal");
    if (m) m.style.display = "flex";
}
function closeCartModal() { const m = document.getElementById("cartModal"); if (m) m.style.display = "none"; }
function closeOrderConfirmModal() { const m = document.getElementById("orderConfirmModal"); if (m) m.style.display = "none"; }
function closeOrderDetailModal() { const m = document.getElementById("orderDetailModal"); if (m) m.style.display = "none"; }

async function openOrderDetailModal(orderId) {
    const modal = document.getElementById("orderDetailModal");
    const body = document.getElementById("orderDetailBody");
    if (!modal || !body) return;
    body.innerHTML = `<div class="empty-state">Loading order details...</div>`;
    modal.style.display = "flex";
    try {
        const o = await API.request(`/customer/orders/${encodeURIComponent(orderId)}`);
        body.innerHTML = `
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px; flex-wrap:wrap; gap:8px;">
                <strong style="font-family:var(--font-display); font-size:22px; color:var(--espresso);">#${escapeHtml(o.order_number)}</strong>
                <span class="badge ${getBadgeClass(o.status)}">${escapeHtml(o.status)}</span>
            </div>
            <div style="background:var(--linen-soft); border:1px solid var(--border-color); border-radius:var(--radius-sm); padding:14px 16px; font-size:13.5px; line-height:1.6; margin-bottom:14px;">
                <div><strong>Product:</strong> ${escapeHtml(o.product_name)}</div>
                <div><strong>Size / Qty:</strong> UK ${escapeHtml(String(o.size))} &middot; ${Number(o.quantity)} pair${o.quantity > 1 ? "s" : ""}</div>
                <div><strong>Unit Price:</strong> ₹${Number(o.unit_price).toLocaleString("en-IN")}</div>
                <div><strong>Total:</strong> <strong>₹${Number(o.total_amount).toLocaleString("en-IN")}</strong></div>
                <div><strong>Payment:</strong> ${getPaymentBadge(o.payment_status, o.refund_status)}</div>
                <div><strong>Delivery Status:</strong> ${escapeHtml(o.delivery_status || "Pending")}</div>
                <div><strong>Address:</strong> ${escapeHtml(o.delivery_address || "—")}</div>
                ${o.customer_phone ? `<div><strong>Mobile:</strong> ${escapeHtml(o.customer_phone)}</div>` : ""}
                ${o.customer_note ? `<div><strong>Note:</strong> ${escapeHtml(o.customer_note)}</div>` : ""}
            </div>
            <div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:flex-end;">
                <button type="button" class="btn btn-secondary" onclick="closeOrderDetailModal(); openReceiptModal(${Number(o.id)});">Receipt</button>
                <button type="button" class="btn btn-dark" onclick="closeOrderDetailModal(); trackCustomerOrder('${escapeHtml(o.order_number)}');">Track Order</button>
            </div>
        `;
    } catch (err) {
        body.innerHTML = `<div class="empty-state">${escapeHtml(err.message || "Could not load order details.")}</div>`;
    }
}

// --- Checkout & Payments ---
async function finalizeCheckoutSuccess(orders, paymentLabel, paymentObj = null) {
    cart = [];
    currentCheckoutIdemKey = null;
    if (window.CartStore) CartStore.clearActive();
    const noteEl = document.getElementById("checkoutNote");
    if (noteEl) noteEl.value = "";
    updateCartUI();
    closeCartModal();

    const firstOrder = orders && orders[0];
    const orderNumbersStr = orders.map(o => `#${o.order_number}`).join(", ");
    showCustomerAlert(`Order ${orderNumbersStr} placed (${paymentLabel}). Sent to Bhanudas's workshop.`, "success");

    const confirmModal = document.getElementById("orderConfirmModal");
    const confirmBody = document.getElementById("orderConfirmBody");
    if (confirmModal && confirmBody && firstOrder) {
        const total = paymentObj ? Number(paymentObj.amount || 0) : orders.reduce((s, o) => s + Number(o.total_amount || 0), 0);
        const shipping = paymentObj ? Number(paymentObj.shipping_amount || 0) : 0;
        const checkoutRef = paymentObj ? paymentObj.checkout_ref : "";
        const methodLabel = paymentObj ? (paymentObj.method === "COD" ? "Cash on Delivery" : "Online Payment (Razorpay)") : paymentLabel;
        const orderDate = firstOrder.created_at || new Date().toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
        const itemsListHtml = orders.map(o =>
            `<li style="margin-bottom:4px;"><strong>${escapeHtml(o.product_name)}</strong> &mdash; UK ${escapeHtml(String(o.size))} &times; ${Number(o.quantity)} (₹${Number(o.total_amount).toLocaleString("en-IN")})</li>`
        ).join("");
        confirmBody.innerHTML = `
            <p style="margin:0 0 12px 0; font-size:14px; color:var(--text-secondary);">Thank you for ordering from Sanand Kolhapuri Footwear. Your order has been saved directly to Bhanudas's workshop queue.</p>
            <div style="background:var(--linen-soft); border:1px solid var(--border-card); border-radius:var(--radius-sm); padding:14px 16px; font-size:13.5px; line-height:1.55; margin-bottom:16px;">
                <div><strong>Order Number(s):</strong> ${escapeHtml(orderNumbersStr)}</div>
                <div><strong>Order Date:</strong> ${escapeHtml(orderDate)}</div>
                ${checkoutRef ? `<div><strong>Payment Ref:</strong> ${escapeHtml(checkoutRef)}</div>` : ""}
                <div><strong>Payment Method:</strong> ${escapeHtml(methodLabel)}</div>
                <div><strong>Payment Status:</strong> ${escapeHtml(paymentLabel)}</div>
                <div><strong>Order Status:</strong> ${escapeHtml(firstOrder.status || "Pending")}</div>
                <div style="margin-top:6px;"><strong>Delivery Address:</strong> ${escapeHtml(firstOrder.delivery_address || "—")}</div>
                <div style="margin-top:8px;"><strong>Products Purchased:</strong><ul style="margin:4px 0 8px 18px; padding:0;">${itemsListHtml}</ul></div>
                <div><strong>Shipping:</strong> ${shipping > 0 ? `₹${shipping.toLocaleString("en-IN")}` : "Free"}</div>
                <div style="margin-top:6px; font-family:var(--font-display); font-size:22px; color:var(--espresso);"><strong>${paymentObj && paymentObj.status === "Paid" ? "Amount Paid:" : "Amount Payable:"}</strong> ₹${total.toLocaleString("en-IN")}</div>
            </div>
            <div style="display:flex; gap:10px; flex-wrap:wrap;">
                <button type="button" class="btn btn-dark" onclick="closeOrderConfirmModal(); openOrderDetailModal(${Number(firstOrder.id)});">View Order Details</button>
                <button type="button" class="btn btn-secondary" onclick="closeOrderConfirmModal(); trackCustomerOrder('${escapeHtml(firstOrder.order_number)}');">Track Order</button>
                <button type="button" class="btn btn-secondary" onclick="closeOrderConfirmModal(); switchCustomerTab('browse');">Continue Shopping</button>
            </div>
        `;
        confirmModal.style.display = "flex";
    }

    await Promise.all([loadCustomerStats(), loadCustomerOrders(), loadCustomerProducts(), loadCustomerPayments()]);
    switchCustomerTab("orders");
}

async function submitOrderFromCart() {
    if (isSubmittingOrder) return;
    showCheckoutModalAlert("");
    if (!cart.length) {
        showCheckoutModalAlert("Your cart is empty. Please add a pair first.", "error");
        return;
    }
    const addressInput = document.getElementById("checkoutAddress");
    const landmarkInput = document.getElementById("checkoutLandmark");
    const areaInput = document.getElementById("checkoutArea");
    const cityInput = document.getElementById("checkoutCity");
    const stateInput = document.getElementById("checkoutState");
    const pinInput = document.getElementById("checkoutPincode");
    const phoneInput = document.getElementById("checkoutPhone");

    const address = (addressInput?.value || "").trim();
    const landmark = (landmarkInput?.value || "").trim();
    const area = (areaInput?.value || "").trim();
    const city = (cityInput?.value || "").trim();
    const state = (stateInput?.value || "").trim();
    const pincode = (pinInput?.value || "").trim();
    const phone = (phoneInput?.value || "").trim();

    if (!phone || phone.replace(/\D/g, "").length < 10) {
        showCheckoutModalAlert("Please enter a valid 10-digit mobile number.", "error");
        if (phoneInput) phoneInput.focus();
        return;
    }
    if (!address || address.length < 5) {
        showCheckoutModalAlert("Please enter your house number and street address.", "error");
        if (addressInput) addressInput.focus();
        return;
    }
    if (!area) {
        showCheckoutModalAlert("Please enter your area or locality.", "error");
        if (areaInput) areaInput.focus();
        return;
    }
    if (!city) {
        showCheckoutModalAlert("Please enter your city.", "error");
        if (cityInput) cityInput.focus();
        return;
    }
    if (!state) {
        showCheckoutModalAlert("Please enter your state.", "error");
        if (stateInput) stateInput.focus();
        return;
    }
    if (!/^[1-9]\d{5}$/.test(pincode)) {
        showCheckoutModalAlert("Please enter a valid 6-digit Indian PIN code (e.g. 416001).", "error");
        if (pinInput) pinInput.focus();
        return;
    }

    const rawNote = (document.getElementById("checkoutNote")?.value || "").trim();
    const customSpecNotes = cart
        .filter(item => (item.customSpec || "").trim())
        .map(item => `[${item.productName} UK ${item.size}] ${item.customSpec}`);
    const customerNote = [rawNote, ...customSpecNotes].filter(Boolean).join(" | ");
    const methodEl = document.querySelector('input[name="paymentMethod"]:checked');
    const paymentMethod = methodEl ? methodEl.value : "ONLINE";

    if (!currentCheckoutIdemKey) currentCheckoutIdemKey = generateIdempotencyKey();

    const submitBtn = document.getElementById("checkoutSubmitBtn");
    if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Processing order..."; }
    isSubmittingOrder = true;
    const user = Auth.getUser();

    try {
        const res = await API.createPaymentOrder({
            items: cart.map(item => ({
                product_id: item.productId,
                product_name: item.productName,
                size: String(item.size),
                quantity: item.quantity
            })),
            delivery_address: address,
            landmark,
            area,
            city,
            state,
            pincode,
            customer_phone: phone || (user ? user.phone || "" : ""),
            customer_note: customerNote,
            payment_method: paymentMethod,
            idempotency_key: currentCheckoutIdemKey
        });

        if (res.checkout_mode === "cod") {
            await finalizeCheckoutSuccess(res.orders, "Cash on Delivery (Pending)", res.payment);
            return;
        }
        if (res.checkout_mode === "sandbox") {
            pendingSandboxCheckout = res;
            closeCartModal();
            document.getElementById("sandboxCheckoutRef").textContent = res.payment.checkout_ref;
            document.getElementById("sandboxAmount").textContent = `₹${Number(res.payment.amount).toLocaleString("en-IN")}`;
            document.getElementById("sandboxPaymentModal").style.display = "flex";
            return;
        }
        if (res.checkout_mode === "razorpay") {
            if (typeof Razorpay === "undefined") {
                await API.cancelPayment(res.payment.checkout_ref, "Razorpay SDK failed to load").catch(() => {});
                currentCheckoutIdemKey = null;
                throw new Error("Payment window could not load. Please disable ad-blockers or select Cash on Delivery.");
            }
            closeCartModal();
            const rzp = new Razorpay({
                key: res.key_id,
                amount: res.amount_paise,
                currency: res.currency,
                name: "Sanand Kolhapuri Footwear",
                description: `Orders: ${res.orders.map(o => "#" + o.order_number).join(", ")}`,
                order_id: res.razorpay_order_id,
                prefill: { name: res.customer.name, email: res.customer.email, contact: res.customer.contact },
                theme: { color: "#30231D" },
                handler: async (response) => {
                    try {
                        const v = await API.verifyPayment({
                            checkout_ref: res.payment.checkout_ref,
                            razorpay_order_id: response.razorpay_order_id,
                            razorpay_payment_id: response.razorpay_payment_id,
                            razorpay_signature: response.razorpay_signature
                        });
                        await finalizeCheckoutSuccess(v.orders, "Paid Online", v.payment);
                    } catch (err) {
                        showCustomerAlert(`Payment verification failed: ${err.message}. Ref: ${res.payment.checkout_ref}.`, "error");
                    }
                },
                modal: {
                    ondismiss: async () => {
                        await API.cancelPayment(res.payment.checkout_ref, "Payment window closed by customer").catch(() => {});
                        currentCheckoutIdemKey = null;
                        showCustomerAlert("Payment cancelled. Your cart and checkout details are preserved, and stock has been restored.", "info");
                        await Promise.all([loadCustomerProducts(), loadCustomerPayments()]);
                    }
                }
            });
            rzp.on("payment.failed", async () => {
                await API.cancelPayment(res.payment.checkout_ref, "Online payment failed").catch(() => {});
                currentCheckoutIdemKey = null;
                showCustomerAlert("Payment failed. Your cart and checkout details are preserved, and stock has been restored.", "error");
                await Promise.all([loadCustomerProducts(), loadCustomerPayments()]);
            });
            rzp.open();
        }
    } catch (err) {
        // Keep cart, address fields & idempotency key intact on temporary failure
        showCheckoutModalAlert(`Checkout failed: ${err.message}. Your cart and details are preserved.`, "error");
    } finally {
        isSubmittingOrder = false;
        if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Place Order"; }
    }
}

async function confirmSandboxPayment() {
    if (!pendingSandboxCheckout) return;
    const btn = document.getElementById("sandboxPayBtn");
    if (btn) { btn.disabled = true; btn.textContent = "Verifying..."; }
    try {
        const verifyRes = await API.verifyPayment({
            checkout_ref: pendingSandboxCheckout.payment.checkout_ref,
            razorpay_order_id: pendingSandboxCheckout.razorpay_order_id,
            razorpay_payment_id: `pay_sandbox_${Date.now()}`
        });
        document.getElementById("sandboxPaymentModal").style.display = "none";
        pendingSandboxCheckout = null;
        await finalizeCheckoutSuccess(verifyRes.orders, "Paid — Sandbox Test", verifyRes.payment);
    } catch (err) {
        showCustomerAlert(err.message || "Sandbox payment failed.", "error");
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = "Simulate Successful Payment"; }
    }
}

async function cancelSandboxPayment() {
    const checkout = pendingSandboxCheckout;
    document.getElementById("sandboxPaymentModal").style.display = "none";
    pendingSandboxCheckout = null;
    currentCheckoutIdemKey = null;
    if (checkout) {
        await API.cancelPayment(checkout.payment.checkout_ref, "Sandbox payment cancelled").catch(() => {});
        await Promise.all([loadCustomerProducts(), loadCustomerPayments()]);
        showCustomerAlert("Test payment cancelled. Cart preserved and stock restored.", "info");
    }
}

// --- Orders, Notifications, Cancel, Receipt, Review ---
function getPaymentBadge(paymentStatus, refundStatus = "None") {
    let base = `<span class="badge badge-pending">${escapeHtml(paymentStatus || "Pending")}</span>`;
    switch (paymentStatus) {
        case "Paid": base = `<span class="badge badge-completed">Paid</span>`; break;
        case "COD": base = `<span class="badge badge-pending">COD</span>`; break;
        case "Refund_Pending": base = `<span class="badge badge-pending">Refund Pending</span>`; break;
        case "Pending": base = `<span class="badge badge-pending">Pending</span>`; break;
        case "Failed": base = `<span class="badge badge-cancelled">Failed</span>`; break;
    }
    if (refundStatus === "Refund_Pending") {
        base += ` <span class="badge badge-pending" style="margin-top:3px;">Refund Pending</span>`;
    } else if (refundStatus === "Refunded") {
        base += ` <span class="badge badge-completed" style="margin-top:3px;">Refunded</span>`;
    }
    return base;
}

function checkOrderStatusNotifications(orders) {
    const storageKey = `artisanos_seen_statuses_${(Auth.getUser() || {}).id || "guest"}`;
    const prevRaw = localStorage.getItem(storageKey);
    const current = {};
    orders.forEach(o => { current[o.order_number] = o.status; });

    if (prevRaw) {
        try {
            const prev = JSON.parse(prevRaw);
            const changed = orders.filter(o => prev[o.order_number] && prev[o.order_number] !== o.status);
            if (changed.length > 0) {
                const banner = document.getElementById("custNotifBanner");
                const txt = document.getElementById("custNotifText");
                if (banner && txt) {
                    const summary = changed.slice(0, 3).map(o => `#${o.order_number} → ${o.status}`).join(" · ");
                    txt.textContent = `Order update: ${summary}`;
                    banner.style.display = "flex";
                }
            }
        } catch (_) {}
    }
    localStorage.setItem(storageKey, JSON.stringify(current));
}

function dismissNotifications() {
    const banner = document.getElementById("custNotifBanner");
    if (banner) banner.style.display = "none";
}

function setOrderFilter(filter, btn) {
    activeOrderFilter = filter;
    document.querySelectorAll("#orderFilterPills .filter-pill").forEach(b => b.classList.remove("active"));
    if (btn) btn.classList.add("active");
    renderOrdersTable();
}

async function loadCustomerOrders() {
    try {
        allOrders = await API.getMyOrders();
        checkOrderStatusNotifications(allOrders);
        renderOrdersTable();
    } catch (err) {
        console.error("Error loading customer orders:", err);
    }
}

function renderOrdersTable() {
    const tbody = document.getElementById("custOrdersTbody");
    if (!tbody) return;

    let filtered = allOrders;
    if (activeOrderFilter === "active") filtered = allOrders.filter(o => !["Delivered", "Cancelled"].includes(o.status));
    else if (activeOrderFilter === "delivered") filtered = allOrders.filter(o => o.status === "Delivered");
    else if (activeOrderFilter === "cancelled") filtered = allOrders.filter(o => o.status === "Cancelled");

    tbody.innerHTML = "";
    if (!filtered.length) {
        tbody.innerHTML = `<tr><td colspan="7" class="empty-state">No orders in this view.</td></tr>`;
        return;
    }

    filtered.forEach(order => {
        const tr = document.createElement("tr");
        const noteHtml = order.customer_note
            ? `<div style="font-size:11.5px; color:var(--text-muted); margin-top:2px;">Note: ${escapeHtml(order.customer_note)}</div>`
            : "";
        const prodIdForReview = order.product_id || (allProducts.find(p => p.name.toLowerCase() === (order.product_name || "").toLowerCase()) || {}).id;
        tr.innerHTML = `
            <td><strong>#${escapeHtml(order.order_number)}</strong></td>
            <td>${escapeHtml(order.product_name)}${noteHtml}</td>
            <td>Size ${escapeHtml(String(order.size))} &middot; ${order.quantity} pr</td>
            <td><strong>₹${Number(order.total_amount).toLocaleString("en-IN")}</strong></td>
            <td>${getPaymentBadge(order.payment_status, order.refund_status)}</td>
            <td>
                <span class="badge ${getBadgeClass(order.status)}">${escapeHtml(order.status)}</span>
                <div style="font-size:11px; color:var(--text-muted); margin-top:3px;">${escapeHtml(order.delivery_status || "")}</div>
            </td>
            <td>
                <div class="order-actions-group">
                    <button type="button" class="btn btn-secondary btn-xs" onclick="openOrderDetailModal(${Number(order.id)})">Details</button>
                    <button type="button" class="btn btn-secondary btn-xs" onclick="trackCustomerOrder('${escapeHtml(order.order_number)}')">Track</button>
                    <button type="button" class="btn btn-secondary btn-xs" onclick="openReceiptModal(${Number(order.id)})">Receipt</button>
                    <button type="button" class="btn btn-secondary btn-xs" onclick="reorderItem(${Number(order.id)})">Reorder</button>
                    ${order.status === "Pending" ? `<button type="button" class="btn-reject-order btn-xs" onclick="cancelPendingOrder(${order.id}, '${escapeHtml(order.order_number)}')">Cancel</button>` : ""}
                    ${order.status === "Delivered" && prodIdForReview ? `<button type="button" class="btn btn-primary btn-xs" onclick="openReviewModal(${prodIdForReview}, '${escapeHtml(String(order.product_name || "").replace(/'/g, "\\'"))}')">Review</button>` : ""}
                </div>
            </td>
        `;
        tbody.appendChild(tr);
    });
}

async function cancelPendingOrder(orderId, orderNum) {
    if (!confirm(`Cancel Order #${orderNum}? It has not entered crafting yet and reserved stock will be restored.`)) return;
    try {
        const res = await API.cancelCustomerOrder(orderId);
        showCustomerAlert(res.message || `Order #${orderNum} cancelled.`, "info");
        await Promise.all([loadCustomerStats(), loadCustomerOrders(), loadCustomerProducts(), loadCustomerPayments()]);
    } catch (err) {
        showCustomerAlert(err.message || "Could not cancel order.", "error");
    }
}

async function openReceiptModal(orderId) {
    const modal = document.getElementById("receiptModal");
    const body = document.getElementById("receiptBody");
    body.innerHTML = `<div class="empty-state">Loading receipt...</div>`;
    modal.style.display = "flex";
    try {
        const data = await API.getOrderReceipt(orderId);
        const o = data.order;
        const p = data.payment;
        body.innerHTML = `
            <div style="border-bottom:1px solid var(--border-color); padding-bottom:14px; margin-bottom:16px; display:flex; justify-content:space-between; flex-wrap:wrap; gap:10px; align-items:center;">
                <div>
                    <img src="assets/logo-sanand.svg" alt="Sanand Kolhapuri Footwear" style="height:52px; width:auto; display:block; margin-bottom:4px;">
                    <div style="font-size:12px; color:var(--text-muted);">${escapeHtml(data.workshop.location)} &middot; ${escapeHtml(data.workshop.email)}</div>
                </div>
                <div style="text-align:right;">
                    <div style="font-size:11px; text-transform:uppercase; letter-spacing:0.08em; color:var(--text-muted);">Order Receipt</div>
                    <div style="font-weight:700; font-size:16px;">#${escapeHtml(o.order_number)}</div>
                    <div style="font-size:12px; color:var(--text-muted);">${escapeHtml(o.created_at)}</div>
                </div>
            </div>
            <div style="display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:16px; font-size:13px;">
                <div>
                    <strong style="display:block; font-size:11px; text-transform:uppercase; letter-spacing:0.06em; color:var(--text-muted); margin-bottom:4px;">Billed / Shipped To</strong>
                    <strong>${escapeHtml(o.customer_name)}</strong><br>
                    ${escapeHtml(o.delivery_address || "—")}<br>
                    ${escapeHtml(o.customer_phone || "")}
                </div>
                <div>
                    <strong style="display:block; font-size:11px; text-transform:uppercase; letter-spacing:0.06em; color:var(--text-muted); margin-bottom:4px;">Payment Summary</strong>
                    Status: <strong>${escapeHtml(o.payment_status)}</strong><br>
                    ${p ? `Method: ${escapeHtml(p.method)}<br>Ref: ${escapeHtml(p.checkout_ref)}${p.payment_id ? `<br>Payment ID: ${escapeHtml(p.payment_id)}` : ""}` : "Direct Workshop Record"}
                </div>
            </div>
            <table style="margin-bottom:14px;">
                <thead><tr><th>Item</th><th>Size</th><th>Qty</th><th style="text-align:right;">Unit</th><th style="text-align:right;">Amount</th></tr></thead>
                <tbody>
                    <tr>
                        <td><strong>${escapeHtml(o.product_name)}</strong></td>
                        <td>UK ${escapeHtml(String(o.size))}</td>
                        <td>${o.quantity}</td>
                        <td style="text-align:right;">₹${Number(o.unit_price).toLocaleString("en-IN")}</td>
                        <td style="text-align:right;"><strong>₹${Number(o.total_amount).toLocaleString("en-IN")}</strong></td>
                    </tr>
                </tbody>
            </table>
            ${o.customer_note ? `<div style="font-size:12.5px; color:var(--text-secondary); background:var(--bg-page); padding:10px 12px; border-radius:var(--radius-sm); margin-bottom:12px;"><strong>Customer Note:</strong> ${escapeHtml(o.customer_note)}</div>` : ""}
            <div style="display:flex; justify-content:flex-end; align-items:baseline; gap:12px; padding-top:10px; border-top:1px solid var(--border-color);">
                <span style="font-size:13px; color:var(--text-muted);">Total (inclusive of taxes)</span>
                <span style="font-family:var(--font-display); font-size:28px; font-weight:700; color:var(--leather-dark);">₹${Number(o.total_amount).toLocaleString("en-IN")}</span>
            </div>
        `;
    } catch (err) {
        body.innerHTML = `<div class="empty-state">${escapeHtml(err.message || "Could not load receipt.")}</div>`;
    }
}

function closeReceiptModal() { const m = document.getElementById("receiptModal"); if (m) m.style.display = "none"; }

function openReviewModal(productId, productName) {
    activeReviewProductId = productId;
    activeReviewRating = 5;
    document.getElementById("reviewProductLabel").textContent = productName;
    document.getElementById("reviewComment").value = "";
    setReviewRating(5);
    document.getElementById("reviewModal").style.display = "flex";
}

function closeReviewModal() { document.getElementById("reviewModal").style.display = "none"; }

function setReviewRating(val) {
    activeReviewRating = val;
    const btns = document.querySelectorAll("#starPicker button");
    btns.forEach((b, idx) => b.classList.toggle("lit", idx < val));
}

async function submitReview() {
    if (!activeReviewProductId) return;
    const btn = document.getElementById("submitReviewBtn");
    btn.disabled = true;
    try {
        const res = await API.submitProductReview(activeReviewProductId, activeReviewRating, document.getElementById("reviewComment").value.trim());
        closeReviewModal();
        showCustomerAlert(res.message || "Review published.", "success");
        await loadCustomerProducts();
    } catch (err) {
        showCustomerAlert(err.message || "Could not submit review.", "error");
    } finally {
        btn.disabled = false;
    }
}

async function loadCustomerPayments() {
    const tbody = document.getElementById("custPaymentsTbody");
    if (!tbody) return;
    try {
        const rows = await API.getMyPayments();
        tbody.innerHTML = "";
        if (!rows.length) {
            tbody.innerHTML = `<tr><td colspan="6" class="empty-state">No payment transactions recorded yet.</td></tr>`;
            return;
        }
        rows.forEach(p => {
            const tr = document.createElement("tr");
            const dateStr = p.created_at ? new Date(p.created_at).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "—";
            const badgeClass = p.status === "Paid" ? "badge-completed" : p.status === "Failed" ? "badge-cancelled" : "badge-pending";
            tr.innerHTML = `
                <td><strong>${escapeHtml(p.checkout_ref)}</strong></td>
                <td>${dateStr}</td>
                <td>${escapeHtml(p.method)}${p.provider === "razorpay_sandbox" ? " (Sandbox)" : ""}</td>
                <td><strong>₹${Number(p.amount).toLocaleString("en-IN")}</strong></td>
                <td><span class="badge ${badgeClass}">${escapeHtml(p.status)}</span></td>
                <td><small style="color:var(--text-muted);">${escapeHtml(p.provider_payment_id || "—")}</small></td>
            `;
            tbody.appendChild(tr);
        });
    } catch (err) {
        console.warn("Payment history load error:", err);
    }
}

async function trackCustomerOrder(orderNumber) {
    try {
        const trackData = await API.trackOrder(orderNumber);
        const section = document.getElementById("activeTrackingSection");
        if (!section) return;
        section.style.display = "block";
        section.scrollIntoView({ behavior: "smooth" });

        document.getElementById("trackOrderTitle").textContent = `Tracking #${trackData.order_number} — ${trackData.product_name} (UK ${trackData.size})`;
        document.getElementById("trackOrderSubtitle").textContent = `Ordered ${trackData.created_at} · ${trackData.delivery_address}`;

        const badge = document.getElementById("trackStatusBadge");
        badge.className = `badge ${getBadgeClass(trackData.current_status)}`;
        badge.textContent = trackData.current_status;

        const statusToStepKey = {
            "Pending": "Placed",
            "Confirmed": "Confirmed",
            "In Production": "Production",
            "Ready for Dispatch": "Ready",
            "Assigned to Delivery": "Ready",
            "Out for Delivery": "Dispatched",
            "Delivered": "Delivered"
        };
        const currentStepKey = statusToStepKey[trackData.current_status] || "";
        document.getElementById("trackingTimelineSteps").innerHTML = trackData.steps.map((step, idx) => `
            <div class="timeline-step ${step.completed ? 'completed' : ''} ${step.key === currentStepKey ? 'active' : ''}">
                <div class="timeline-dot">${step.completed ? '✓' : (idx + 1)}</div>
                <div class="timeline-title">${escapeHtml(step.title)}</div>
            </div>
        `).join("");

        const notesBox = document.getElementById("trackDeliveryNotes");
        if (trackData.current_status === "Cancelled") {
            notesBox.innerHTML = `<strong>Order Cancelled:</strong> ${escapeHtml(trackData.delivery_status || "This order was cancelled.")}`;
            notesBox.style.background = "var(--status-canc-bg)";
            notesBox.style.borderLeftColor = "var(--status-canc-text)";
        } else if (trackData.current_status === "Pending") {
            notesBox.innerHTML = `<strong>Awaiting Confirmation:</strong> Bhanudas is reviewing material availability before crafting begins.`;
            notesBox.style.background = "var(--status-pending-bg)";
            notesBox.style.borderLeftColor = "var(--accent-gold)";
        } else if (trackData.delivery && trackData.delivery.status !== "Rejected") {
            const partnerName = trackData.delivery.delivery_partner ? escapeHtml(trackData.delivery.delivery_partner) : "Assigned partner";
            const delivCode = trackData.delivery.delivery_code ? ` (Code: #${escapeHtml(trackData.delivery.delivery_code)})` : "";
            notesBox.innerHTML = `<strong>Delivery Partner Update:</strong> ${escapeHtml(trackData.delivery.status)} &middot; Partner: <strong>${partnerName}</strong>${delivCode}.`;
            notesBox.style.background = "var(--linen-soft)";
            notesBox.style.borderLeftColor = "var(--brass)";
        } else if (trackData.current_status === "Ready for Dispatch") {
            notesBox.innerHTML = `<strong>Ready for Dispatch:</strong> Your handcrafted pair is packed and awaiting rider assignment.`;
            notesBox.style.background = "var(--status-comp-bg)";
            notesBox.style.borderLeftColor = "var(--status-comp-text)";
        } else if (trackData.current_status === "Confirmed") {
            notesBox.innerHTML = `<strong>Confirmed:</strong> Order confirmed by Bhanudas and queued for crafting.`;
            notesBox.style.background = "var(--bg-page)";
            notesBox.style.borderLeftColor = "var(--accent-gold)";
        } else {
            notesBox.innerHTML = `<strong>In Handcrafted Production:</strong> Your pair is being cut, stitched, and finished in the Kolhapur workshop.`;
            notesBox.style.background = "var(--bg-page)";
            notesBox.style.borderLeftColor = "var(--accent-gold)";
        }
    } catch (err) {
        showCustomerAlert(err.message || "Failed to load tracking details.", "error");
    }
}

async function loadCustomerProfileData() {
    try {
        const data = await API.getCustomerProfile();
        const el = (id) => document.getElementById(id);
        if (el("profName")) el("profName").value = data.name || "";
        if (el("profEmail")) el("profEmail").value = data.email || "";
        if (el("profPhone")) el("profPhone").value = data.phone || "";
        if (el("profAddress")) el("profAddress").value = data.address || "";
        if (el("profCity")) el("profCity").value = data.city || "Kolhapur";
        if (el("profState")) el("profState").value = data.state || "Maharashtra";
        if (el("profPincode")) el("profPincode").value = data.pincode || "";
        if (el("checkoutName")) el("checkoutName").value = data.name || "";
        if (el("checkoutEmail")) el("checkoutEmail").value = data.email || "";
        if (el("checkoutAddress") && data.address) el("checkoutAddress").value = data.address;
        if (el("checkoutCity")) el("checkoutCity").value = data.city || "Kolhapur";
        if (el("checkoutState")) el("checkoutState").value = data.state || "Maharashtra";
        if (el("checkoutPincode") && data.pincode) el("checkoutPincode").value = data.pincode;
        if (el("checkoutPhone") && data.phone) el("checkoutPhone").value = data.phone;
    } catch (err) {
        console.warn("Profile fetch error:", err);
    }
}

async function handleProfileSubmit() {
    const pincode = (document.getElementById("profPincode")?.value || "").trim();
    if (pincode && !/^[1-9]\d{5}$/.test(pincode)) {
        showCustomerAlert("Please enter a valid 6-digit Indian PIN code.", "error");
        return;
    }
    try {
        await API.updateCustomerProfile({
            name: document.getElementById("profName").value.trim(),
            phone: document.getElementById("profPhone").value.trim(),
            address: document.getElementById("profAddress").value.trim(),
            city: document.getElementById("profCity").value.trim(),
            state: (document.getElementById("profState")?.value || "Maharashtra").trim(),
            pincode
        });
        await loadCustomerProfileData();
        showCustomerAlert("Profile updated successfully.", "success");
    } catch (err) {
        showCustomerAlert(err.message || "Failed to update profile.", "error");
    }
}

async function handlePasswordChange() {
    const cur = document.getElementById("curPassword")?.value || "";
    const next = document.getElementById("newPassword")?.value || "";
    const btn = document.getElementById("changePwdBtn");
    if (next.length < 8) {
        showCustomerAlert("New password must be at least 8 characters.", "error");
        return;
    }
    if (btn) { btn.disabled = true; btn.textContent = "Updating..."; }
    try {
        const res = await API.changePassword(cur, next);
        document.getElementById("changePasswordForm").reset();
        showCustomerAlert(res.message || "Password updated successfully.", "success");
    } catch (err) {
        showCustomerAlert(err.message || "Could not update password.", "error");
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = "Update Password"; }
    }
}

function switchCustomerTab(tabName) {
    ["browse", "orders", "wishlist", "payments", "profile"].forEach(t => {
        const cap = t.charAt(0).toUpperCase() + t.slice(1);
        const btn = document.getElementById(`tab${cap}Btn`);
        const content = document.getElementById(`tab${cap}Content`);
        if (btn) btn.classList.toggle("active", t === tabName);
        if (content) content.style.display = t === tabName ? "block" : "none";
    });
    if (tabName === "payments") loadCustomerPayments();
    if (tabName === "wishlist") loadWishlist();
}

function showCustomerAlert(message, type = "success") {
    const box = document.getElementById("customerAlert");
    if (!box) return;
    box.className = `alert-box alert-${type}`;
    box.textContent = message;
    box.style.display = "flex";
    setTimeout(() => { box.style.display = "none"; }, 4500);
}

function getBadgeClass(status) {
    switch (status) {
        case "Pending": return "badge-pending";
        case "Confirmed": case "In Production": case "Ready for Dispatch": case "Assigned to Delivery": case "Out for Delivery": return "badge-production";
        case "Completed": case "Delivered": return "badge-completed";
        case "Cancelled": return "badge-cancelled";
        default: return "badge-pending";
    }
}

function escapeHtml(text) {
    if (typeof text !== "string") return String(text ?? "");
    return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function openCustSizeChart() { const m = document.getElementById("custSizeChartModal"); if (m) m.style.display = "flex"; }
function closeCustSizeChart() {
    const m = document.getElementById("custSizeChartModal");
    if (m) m.style.display = "none";
    const vid = document.getElementById("custSizeGuideVideo");
    if (vid && typeof vid.pause === "function") vid.pause();
}
