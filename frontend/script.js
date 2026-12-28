// ==========================================================================
// ArtisanOS — Core JavaScript Application Logic
// Module 1: Order Management (Full CRUD, Storage, Dynamic Statistics)
// Module 2: Products Foundation (Preserved & Extensible)
// ==========================================================================

const ORDERS_STORAGE_KEY = "orders";
let activeFilter = "all";

// ==========================================================================
// 1. ORDERS PERSISTENCE & DATA MANAGEMENT
// ==========================================================================

/**
 * Seed initial sample orders if localStorage is empty.
 * Migrates old legacy 'order' key if present.
 */
function initializeOrdersStorage() {
    // Migration check for legacy singular 'order' key
    const legacyOrderData = localStorage.getItem("order");
    if (legacyOrderData && !localStorage.getItem(ORDERS_STORAGE_KEY)) {
        try {
            const parsed = JSON.parse(legacyOrderData);
            if (Array.isArray(parsed) && parsed.length > 0) {
                localStorage.setItem(ORDERS_STORAGE_KEY, JSON.stringify(parsed));
                localStorage.removeItem("order");
            }
        } catch (e) {
            console.warn("Legacy order migration skipped:", e);
        }
    }

    // Clear any mock orders from localStorage to prevent polluting live backend data
    localStorage.removeItem("order");
    // Only initialize empty array if not present
    if (!localStorage.getItem(ORDERS_STORAGE_KEY)) {
        localStorage.setItem(ORDERS_STORAGE_KEY, JSON.stringify([]));
    }
}

/**
 * Retrieve all orders from localStorage
 * @returns {Array} List of order objects
 */
function getOrders() {
    try {
        const data = localStorage.getItem(ORDERS_STORAGE_KEY);
        return data ? JSON.parse(data) : [];
    } catch (err) {
        console.error("Error reading orders from localStorage:", err);
        return [];
    }
}

/**
 * Save orders list to localStorage
 * @param {Array} ordersList - The updated array of orders
 */
function saveOrders(ordersList) {
    try {
        localStorage.setItem(ORDERS_STORAGE_KEY, JSON.stringify(ordersList));
    } catch (err) {
        console.error("Error saving orders to localStorage:", err);
        showAlert("Failed to save order to local storage.", "error");
    }
}

/**
 * Generate sequential order ID like ORD-101, ORD-102
 * @param {Array} orders - Existing orders
 * @returns {string} New order ID
 */
function generateOrderId(orders) {
    let maxId = 100;
    orders.forEach(order => {
        if (typeof order.id === "string" && order.id.startsWith("ORD-")) {
            const num = parseInt(order.id.replace("ORD-", ""), 10);
            if (!isNaN(num) && num > maxId) {
                maxId = num;
            }
        } else if (typeof order.id === "number" && order.id > maxId && order.id < 100000) {
            maxId = order.id;
        }
    });
    return `ORD-${maxId + 1}`;
}

// ==========================================================================
// 2. ORDER OPERATIONS (ADD, EDIT, UPDATE, DELETE, STATUS CHANGE)
// ==========================================================================

/**
 * Main dispatcher for order form submission (Handles both Add and Update)
 */
function handleOrderSubmit() {
    const editingIdInput = document.getElementById("editingOrderId");
    const editingId = editingIdInput ? editingIdInput.value.trim() : "";

    if (editingId) {
        updateOrder(editingId);
    } else {
        addOrder();
    }
}

/**
 * Add a new order to the system
 */
function addOrder() {
    const customerInput = document.getElementById("customerName");
    const productInput = document.getElementById("productName");
    const sizeInput = document.getElementById("size");
    const quantityInput = document.getElementById("quantity");
    const statusInput = document.getElementById("orderStatus");

    const customer = customerInput ? customerInput.value.trim() : "";
    const product = productInput ? productInput.value.trim() : "";
    const size = sizeInput ? sizeInput.value.trim() : "";
    const quantityVal = quantityInput ? quantityInput.value.trim() : "";
    const status = statusInput ? statusInput.value : "Pending";

    // 1. Data Validation
    if (!customer) {
        showAlert("Please enter the customer name.", "error");
        customerInput && customerInput.focus();
        return;
    }

    if (!product) {
        showAlert("Please enter the chappal design or product name.", "error");
        productInput && productInput.focus();
        return;
    }

    if (!size) {
        showAlert("Please select a chappal size.", "error");
        sizeInput && sizeInput.focus();
        return;
    }

    const quantity = parseInt(quantityVal, 10);
    if (isNaN(quantity) || quantity <= 0) {
        showAlert("Quantity must be greater than 0.", "error");
        quantityInput && quantityInput.focus();
        return;
    }

    const orders = getOrders();
    const newId = generateOrderId(orders);

    const now = new Date();
    const formattedDate = now.toLocaleDateString("en-IN", {
        day: "2-digit",
        month: "short",
        year: "numeric"
    });

    // 2. Create Order Object
    const newOrder = {
        id: newId,
        customer: customer,
        product: product,
        size: size,
        quantity: quantity,
        status: status,
        date: formattedDate,
        rawDate: now.toISOString()
    };

    // 3. Store in Orders Array and save to localStorage
    orders.unshift(newOrder); // Add to beginning of list
    saveOrders(orders);

    // 4. Reset Form
    clearOrderForm();

    // 5. Update Table & Statistics
    displayOrders();
    showAlert(`Order #${newId} for ${customer} has been added successfully!`, "success");
}

/**
 * Load an existing order into the form for editing
 * @param {string} orderId - ID of order to edit
 */
function editOrder(orderId) {
    const orders = getOrders();
    const order = orders.find(o => String(o.id) === String(orderId));

    if (!order) {
        showAlert(`Order #${orderId} could not be found.`, "error");
        return;
    }

    // Populate form fields
    const customerInput = document.getElementById("customerName");
    const productInput = document.getElementById("productName");
    const sizeInput = document.getElementById("size");
    const quantityInput = document.getElementById("quantity");
    const statusInput = document.getElementById("orderStatus");
    const editingIdInput = document.getElementById("editingOrderId");
    const submitBtn = document.getElementById("orderSubmitBtn");
    const cancelBtn = document.getElementById("cancelEditBtn");
    const formTitle = document.getElementById("formTitle");
    const formSubtitle = document.getElementById("formSubtitle");

    if (customerInput) customerInput.value = order.customer;
    if (productInput) productInput.value = order.product;
    if (sizeInput) sizeInput.value = order.size;
    if (quantityInput) quantityInput.value = order.quantity;
    if (statusInput) statusInput.value = order.status;
    if (editingIdInput) editingIdInput.value = order.id;

    // Switch button to "Update Order"
    if (submitBtn) {
        submitBtn.textContent = "Update Order";
        submitBtn.classList.add("btn-update");
    }

    // Show Cancel button
    if (cancelBtn) {
        cancelBtn.style.display = "inline-flex";
    }

    if (formTitle) {
        formTitle.textContent = `Edit Order #${order.id}`;
    }

    if (formSubtitle) {
        formSubtitle.textContent = `Modify details for ${order.customer}'s order`;
    }

    // Smooth scroll to form
    const formCard = document.querySelector(".form-card");
    if (formCard) {
        formCard.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    if (customerInput) customerInput.focus();

    showAlert(`Editing Order #${order.id}. Modify the fields and click 'Update Order'.`, "info");
}

/**
 * Save modifications to an existing order (prevents duplicate creation)
 * @param {string} orderId - ID of order being updated
 */
function updateOrder(orderId) {
    const customerInput = document.getElementById("customerName");
    const productInput = document.getElementById("productName");
    const sizeInput = document.getElementById("size");
    const quantityInput = document.getElementById("quantity");
    const statusInput = document.getElementById("orderStatus");

    const customer = customerInput ? customerInput.value.trim() : "";
    const product = productInput ? productInput.value.trim() : "";
    const size = sizeInput ? sizeInput.value.trim() : "";
    const quantityVal = quantityInput ? quantityInput.value.trim() : "";
    const status = statusInput ? statusInput.value : "Pending";

    // Validation
    if (!customer || !product || !size) {
        showAlert("Please fill all required fields.", "error");
        return;
    }

    const quantity = parseInt(quantityVal, 10);
    if (isNaN(quantity) || quantity <= 0) {
        showAlert("Quantity must be greater than 0.", "error");
        return;
    }

    const orders = getOrders();
    const orderIndex = orders.findIndex(o => String(o.id) === String(orderId));

    if (orderIndex === -1) {
        showAlert("Order could not be found to update.", "error");
        return;
    }

    // Modify existing order in place (preserving creation date and ID)
    orders[orderIndex].customer = customer;
    orders[orderIndex].product = product;
    orders[orderIndex].size = size;
    orders[orderIndex].quantity = quantity;
    orders[orderIndex].status = status;
    orders[orderIndex].lastModified = new Date().toISOString();

    // Save entire updated orders array
    saveOrders(orders);

    // Reset edit state
    cancelEdit(false);

    // Refresh UI
    displayOrders();
    showAlert(`Order #${orderId} updated successfully!`, "success");
}

/**
 * Cancel edit mode and restore form to "Add Order" state
 * @param {boolean} clearAlerts - Whether to clear the alert banner
 */
function cancelEdit(clearAlerts = true) {
    clearOrderForm();

    const editingIdInput = document.getElementById("editingOrderId");
    const submitBtn = document.getElementById("orderSubmitBtn");
    const cancelBtn = document.getElementById("cancelEditBtn");
    const formTitle = document.getElementById("formTitle");
    const formSubtitle = document.getElementById("formSubtitle");

    if (editingIdInput) editingIdInput.value = "";

    if (submitBtn) {
        submitBtn.textContent = "Add Order";
        submitBtn.classList.remove("btn-update");
    }

    if (cancelBtn) {
        cancelBtn.style.display = "none";
    }

    if (formTitle) {
        formTitle.textContent = "Add New Order";
    }

    if (formSubtitle) {
        formSubtitle.textContent = "Enter customer requirements to register a new order";
    }

    if (clearAlerts) {
        const alertBox = document.getElementById("orderAlert");
        if (alertBox) alertBox.style.display = "none";
    }
}

/**
 * Delete an order after confirmation
 * @param {string} orderId - ID of order to delete
 */
function deleteOrder(orderId) {
    if (!confirm(`Are you sure you want to delete order #${orderId}? This cannot be undone.`)) {
        return;
    }

    let orders = getOrders();
    const existing = orders.find(o => String(o.id) === String(orderId));

    if (!existing) {
        showAlert("Order not found.", "error");
        return;
    }

    // If currently editing this order, reset form
    const editingIdInput = document.getElementById("editingOrderId");
    if (editingIdInput && String(editingIdInput.value) === String(orderId)) {
        cancelEdit(true);
    }

    orders = orders.filter(o => String(o.id) !== String(orderId));
    saveOrders(orders);

    displayOrders();
    showAlert(`Order #${orderId} has been deleted successfully.`, "success");
}

/**
 * Quick status changer from table dropdown
 * @param {string} orderId - ID of order
 * @param {string} newStatus - New status value
 */
function changeOrderStatus(orderId, newStatus) {
    const orders = getOrders();
    const order = orders.find(o => String(o.id) === String(orderId));

    if (order) {
        order.status = newStatus;
        order.lastModified = new Date().toISOString();
        saveOrders(orders);
        displayOrders();
        showAlert(`Order #${orderId} status changed to '${newStatus}'.`, "success");
    }
}

/**
 * Clear all form input fields
 */
function clearOrderForm() {
    const customerInput = document.getElementById("customerName");
    const productInput = document.getElementById("productName");
    const sizeInput = document.getElementById("size");
    const quantityInput = document.getElementById("quantity");
    const statusInput = document.getElementById("orderStatus");

    if (customerInput) customerInput.value = "";
    if (productInput) productInput.value = "";
    if (sizeInput) sizeInput.value = "";
    if (quantityInput) quantityInput.value = "1";
    if (statusInput) statusInput.value = "Pending";
}

// ==========================================================================
// 3. DISPLAY ORDERS & TABLE RENDERING
// ==========================================================================

/**
 * Return CSS badge class for a status
 */
function getBadgeClass(status) {
    switch (status) {
        case "Pending":
            return "badge-pending";
        case "In Production":
            return "badge-production";
        case "Completed":
            return "badge-completed";
        case "Cancelled":
            return "badge-cancelled";
        default:
            return "badge-pending";
    }
}

/**
 * Return icon for status
 */
function getStatusIcon(status) {
    switch (status) {
        case "Pending":
            return "⏳";
        case "In Production":
            return "🔨";
        case "Completed":
            return "✅";
        case "Cancelled":
            return "❌";
        default:
            return "📌";
    }
}

/**
 * Render orders into the table and recalculate statistics
 * @param {Array|null} customList - Optional filtered list to render
 */
function displayOrders(customList = null) {
    const orderListTbody = document.getElementById("orderList");
    const allOrders = getOrders();

    // Recalculate statistics across all orders
    updateOrderStatistics(allOrders);

    // If on a page without the order table, exit cleanly
    if (!orderListTbody) {
        return;
    }

    orderListTbody.innerHTML = "";

    // Determine orders to render
    let ordersToRender = customList !== null ? customList : allOrders;

    // Apply active filter pill if not already a search result
    if (customList === null && activeFilter !== "all") {
        ordersToRender = allOrders.filter(o => o.status === activeFilter);
    }

    if (ordersToRender.length === 0) {
        const emptyRow = document.createElement("tr");
        emptyRow.innerHTML = `
            <td colspan="8" class="empty-state">
                <div class="empty-state-icon">👡</div>
                <p><strong>No orders found</strong></p>
                <p style="font-size: 13px; color: #8c7b86;">Add a new handcrafted Kolhapuri order using the form above.</p>
            </td>
        `;
        orderListTbody.appendChild(emptyRow);
        return;
    }

    ordersToRender.forEach(order => {
        const row = document.createElement("tr");

        row.innerHTML = `
            <td><strong>#${order.id}</strong></td>
            <td>${escapeHtml(order.customer)}</td>
            <td>${escapeHtml(order.product)}</td>
            <td>Size ${escapeHtml(String(order.size))}</td>
            <td>${order.quantity} pair${order.quantity > 1 ? "s" : ""}</td>
            <td>
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                    <span class="badge ${getBadgeClass(order.status)}">
                        ${getStatusIcon(order.status)} ${order.status}
                    </span>
                    <select class="table-status-select" onchange="changeOrderStatus('${order.id}', this.value)" title="Change status directly">
                        <option value="Pending" ${order.status === "Pending" ? "selected" : ""}>Pending</option>
                        <option value="In Production" ${order.status === "In Production" ? "selected" : ""}>In Production</option>
                        <option value="Completed" ${order.status === "Completed" ? "selected" : ""}>Completed</option>
                        <option value="Cancelled" ${order.status === "Cancelled" ? "selected" : ""}>Cancelled</option>
                    </select>
                </div>
            </td>
            <td>${order.date || "—"}</td>
            <td>
                <div class="table-actions">
                    <button type="button" class="btn-action btn-edit" onclick="editOrder('${order.id}')" title="Edit Order #${order.id}">
                        ✏️ Edit
                    </button>
                    <button type="button" class="btn-action btn-delete" onclick="deleteOrder('${order.id}')" title="Delete Order #${order.id}">
                        🗑️ Delete
                    </button>
                </div>
            </td>
        `;

        orderListTbody.appendChild(row);
    });
}

/**
 * Filter orders by status pill
 */
function filterByStatus(status, pillElement) {
    activeFilter = status;

    // Update active pill styling
    const pills = document.querySelectorAll(".filter-pill");
    pills.forEach(p => p.classList.remove("active"));
    if (pillElement) {
        pillElement.classList.add("active");
    }

    const searchInput = document.getElementById("orderSearchInput");
    if (searchInput) searchInput.value = "";

    displayOrders();
}

/**
 * Search orders dynamically by customer name, product, or order ID
 */
function handleSearchOrders() {
    const searchInput = document.getElementById("orderSearchInput");
    const query = searchInput ? searchInput.value.trim().toLowerCase() : "";
    const allOrders = getOrders();

    if (!query) {
        displayOrders();
        return;
    }

    const filtered = allOrders.filter(order => {
        const idMatch = String(order.id).toLowerCase().includes(query);
        const customerMatch = (order.customer || "").toLowerCase().includes(query);
        const productMatch = (order.product || "").toLowerCase().includes(query);
        const sizeMatch = String(order.size || "").toLowerCase().includes(query);
        const statusMatch = (order.status || "").toLowerCase().includes(query);

        return idMatch || customerMatch || productMatch || sizeMatch || statusMatch;
    });

    displayOrders(filtered);
}

// ==========================================================================
// 4. AUTOMATIC STATISTICS CALCULATION
// ==========================================================================

/**
 * Dynamically calculate and update Order Statistics
 * @param {Array} orders - List of all orders
 */
function updateOrderStatistics(orders) {
    const pending = orders.filter(o => o.status === "Pending").length;
    const production = orders.filter(o => o.status === "In Production").length;
    const completed = orders.filter(o => o.status === "Completed").length;
    const total = orders.length;

    const pendingElem = document.getElementById("pendingCount");
    const productionElem = document.getElementById("productionCount");
    const completedElem = document.getElementById("completedCount");
    const totalElem = document.getElementById("totalOrdersCount");

    if (pendingElem) pendingElem.textContent = pending;
    if (productionElem) productionElem.textContent = production;
    if (completedElem) completedElem.textContent = completed;
    if (totalElem) totalElem.textContent = total;
}

// ==========================================================================
// 5. DASHBOARD SYNCHRONIZATION
// ==========================================================================

/**
 * Synchronize dashboard metrics on index.html with live order data
 */
function updateDashboardStats() {
    const orders = getOrders();
    const todayStr = new Date().toDateString();

    // Calculate today's orders
    const todayOrdersCount = orders.filter(order => {
        if (!order.rawDate) return false;
        const d = new Date(order.rawDate);
        return d.toDateString() === todayStr;
    }).length;

    const todayOrdersElem = document.getElementById("todayOrders");
    if (todayOrdersElem) {
        // Display today's count (or total if artisan just started today)
        todayOrdersElem.textContent = todayOrdersCount;
    }

    const dashTotalOrders = document.getElementById("dashTotalOrders");
    if (dashTotalOrders) {
        dashTotalOrders.textContent = orders.length;
    }

    const dashPendingOrders = document.getElementById("dashPendingOrders");
    if (dashPendingOrders) {
        dashPendingOrders.textContent = orders.filter(o => o.status === "Pending").length;
    }

    const dashProductionOrders = document.getElementById("dashProductionOrders");
    if (dashProductionOrders) {
        dashProductionOrders.textContent = orders.filter(o => o.status === "In Production").length;
    }

    // Render Recent Orders on Dashboard if container exists
    const dashRecentOrdersTbody = document.getElementById("dashRecentOrdersList");
    if (dashRecentOrdersTbody) {
        dashRecentOrdersTbody.innerHTML = "";
        const recent = orders.slice(0, 5); // top 5 recent orders

        if (recent.length === 0) {
            dashRecentOrdersTbody.innerHTML = `
                <tr>
                    <td colspan="5" class="empty-state" style="padding: 20px;">
                        No orders recorded yet. <a href="order.html">Create your first order</a>.
                    </td>
                </tr>
            `;
        } else {
            recent.forEach(order => {
                const tr = document.createElement("tr");
                tr.innerHTML = `
                    <td><strong>#${order.id}</strong></td>
                    <td>${escapeHtml(order.customer)}</td>
                    <td>${escapeHtml(order.product)}</td>
                    <td>
                        <span class="badge ${getBadgeClass(order.status)}">
                            ${getStatusIcon(order.status)} ${order.status}
                        </span>
                    </td>
                    <td>${order.date || "—"}</td>
                `;
                dashRecentOrdersTbody.appendChild(tr);
            });
        }
    }
}

// ==========================================================================
// 6. UI UTILITIES (ALERTS & ESCAPING)
// ==========================================================================

let alertTimeout = null;

/**
 * Display a user-friendly feedback alert banner
 * @param {string} message - Message text
 * @param {string} type - 'success', 'error', 'info'
 */
function showAlert(message, type = "success") {
    const alertBox = document.getElementById("orderAlert");
    if (!alertBox) return;

    alertBox.className = `alert-box alert-${type}`;
    alertBox.innerHTML = `
        <span>${escapeHtml(message)}</span>
        <button type="button" class="alert-close" onclick="this.parentElement.style.display='none'">&times;</button>
    `;
    alertBox.style.display = "flex";

    if (alertTimeout) {
        clearTimeout(alertTimeout);
    }

    // Auto-dismiss success and error after 4 seconds (keep info persistent while editing)
    if (type !== "info") {
        alertTimeout = setTimeout(() => {
            alertBox.style.display = "none";
        }, 4000);
    }
}

/**
 * Basic HTML escaping helper for safe table rendering
 */
function escapeHtml(text) {
    if (typeof text !== "string") return text;
    return text
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

// ==========================================================================
// 7. PRODUCTS MODULE (PRESERVED & WORKING)
// ==========================================================================

let products = [];

function addProduct() {
    const nameElem = document.getElementById("productName");
    const categoryElem = document.getElementById("productCategory");
    const priceElem = document.getElementById("productPrice");
    const stockElem = document.getElementById("productStock");

    if (!nameElem || !categoryElem || !priceElem || !stockElem) return;

    const name = nameElem.value.trim();
    const category = categoryElem.value.trim();
    const price = priceElem.value.trim();
    const stock = stockElem.value.trim();

    if (name === "" || category === "" || price === "" || stock === "") {
        alert("Please fill all fields.");
        return;
    }

    const product = {
        name: name,
        category: category,
        price: price,
        stock: stock
    };

    products.push(product);
    displayProducts();

    nameElem.value = "";
    categoryElem.value = "";
    priceElem.value = "";
    stockElem.value = "";
}

function displayProducts() {
    const productList = document.getElementById("productList");
    if (!productList) return;

    productList.innerHTML = "";

    products.forEach(function (product) {
        const card = document.createElement("div");
        card.className = "product-card";
        card.innerHTML = `
            <h3>${escapeHtml(product.name)}</h3>
            <p>Category: ${escapeHtml(product.category)}</p>
            <p class="product-price">₹${escapeHtml(product.price)}</p>
            <p>Stock: ${escapeHtml(product.stock)}</p>
        `;
        productList.appendChild(card);
    });
}

// ==========================================================================
// 8. INITIALIZATION ON DOM READY
// ==========================================================================

if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", function () {
        // 1. Initialize orders storage & seed data if needed
        initializeOrdersStorage();

        // 2. Render Orders page if table exists
        if (document.getElementById("orderList")) {
            displayOrders();
        }

        // 3. Render Dashboard stats if on index.html
        if (document.getElementById("todayOrders") || document.getElementById("dashRecentOrdersList")) {
            updateDashboardStats();
        }

        // 4. Render Products if on products.html
        if (document.getElementById("productList")) {
            displayProducts();
        }
    });
}

