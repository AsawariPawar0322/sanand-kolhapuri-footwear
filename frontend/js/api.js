/**
 * ArtisanOS — Centralized REST API Client
 * Automatically manages JWT authorization headers and provides
 * robust communication with the FastAPI backend.
 */

const API_BASE_URL = (typeof window !== "undefined" && window.location && window.location.protocol.startsWith("http"))
    ? `${window.location.origin}/api`
    : "http://127.0.0.1:8000/api";

const API = {
    // Retrieve stored JWT token
    getToken() {
        return localStorage.getItem("artisanos_token");
    },

    // Save auth session
    setSession(token, user) {
        localStorage.setItem("artisanos_token", token);
        localStorage.setItem("artisanos_user", JSON.stringify(user));
        localStorage.setItem("artisanos_role", user.role);
    },

    // Clear auth session & purge mock order data
    clearSession() {
        localStorage.removeItem("artisanos_token");
        localStorage.removeItem("artisanos_user");
        localStorage.removeItem("artisanos_role");
        localStorage.removeItem("orders");
        localStorage.removeItem("order");
    },

    // Current user object
    getCurrentUser() {
        const u = localStorage.getItem("artisanos_user");
        try {
            return u ? JSON.parse(u) : null;
        } catch (e) {
            return null;
        }
    },

    // Generic Fetch Wrapper with Authorization Interceptor
    async request(endpoint, options = {}) {
        const url = `${API_BASE_URL}${endpoint}`;
        const headers = options.headers || {};

        headers["Content-Type"] = "application/json";

        const token = this.getToken();
        if (token) {
            headers["Authorization"] = `Bearer ${token}`;
        }

        const config = {
            ...options,
            headers
        };

        try {
            const response = await fetch(url, config);

            // Handle unauthorized access (expired/invalid token)
            if (response.status === 401) {
                console.warn("Session expired or unauthorized. Redirecting to login...");
                this.clearSession();
                if (!window.location.pathname.endsWith("login.html")) {
                    window.location.href = "login.html?expired=true";
                }
                throw new Error("Unauthorized: Please log in again.");
            }

            // Handle forbidden access (role mismatch)
            if (response.status === 403) {
                const errData = await response.json().catch(() => ({}));
                const msg = errData.detail || "Access forbidden for your account role.";
                console.error("403 Forbidden:", msg);
                throw new Error(msg);
            }

            if (!response.ok) {
                const errData = await response.json().catch(() => ({}));
                const msg = errData.detail || `Request failed with status ${response.status}`;
                throw new Error(msg);
            }

            return await response.json();
        } catch (error) {
            console.error(`API Error on [${options.method || "GET"} ${endpoint}]:`, error);
            throw error;
        }
    },

    // --- Authentication ---
    login(email, password) {
        return this.request("/auth/login", {
            method: "POST",
            body: JSON.stringify({ email, password })
        });
    },

    register(name, email, password, phone = "") {
        return this.request("/auth/register", {
            method: "POST",
            body: JSON.stringify({ name, email, password, phone, role: "CUSTOMER" })
        });
    },

    getMe() {
        return this.request("/auth/me");
    },

    changePassword(currentPassword, newPassword) {
        return this.request("/auth/change-password", {
            method: "POST",
            body: JSON.stringify({ current_password: currentPassword, new_password: newPassword })
        });
    },

    getPublicConfig() {
        return this.request("/config/public");
    },

    // --- Owner APIs ---
    getOwnerDashboard() {
        return this.request("/owner/dashboard");
    },

    getOwnerOrders(statusFilter = "all") {
        const query = statusFilter && statusFilter !== "all" ? `?status_filter=${encodeURIComponent(statusFilter)}` : "";
        return this.request(`/owner/orders${query}`);
    },

    createOwnerOrder(orderData) {
        return this.request("/owner/orders", {
            method: "POST",
            body: JSON.stringify(orderData)
        });
    },

    updateOrderStatus(orderId, status) {
        return this.request(`/owner/orders/${orderId}/status`, {
            method: "PATCH",
            body: JSON.stringify({ status })
        });
    },

    acceptOrder(orderId) {
        return this.request(`/owner/orders/${orderId}/accept`, {
            method: "POST"
        });
    },

    rejectOrder(orderId) {
        return this.request(`/owner/orders/${orderId}/reject`, {
            method: "POST"
        });
    },

    deleteOrder(orderId) {
        return this.request(`/owner/orders/${orderId}`, {
            method: "DELETE"
        });
    },

    getOwnerProducts() {
        return this.request("/owner/products");
    },

    createProduct(productData) {
        return this.request("/owner/products", {
            method: "POST",
            body: JSON.stringify(productData)
        });
    },

    getInventory() {
        return this.request("/owner/inventory");
    },

    addInventoryItem(itemData) {
        return this.request("/owner/inventory", {
            method: "POST",
            body: JSON.stringify(itemData)
        });
    },

    getCustomersDirectory() {
        return this.request("/owner/customers");
    },

    getProductionQueue() {
        return this.request("/owner/production");
    },

    updateProduction(prodId, data) {
        return this.request(`/owner/production/${prodId}`, {
            method: "PATCH",
            body: JSON.stringify(data)
        });
    },

    getAllDeliveries() {
        return this.request("/owner/deliveries");
    },

    async getDeliveryPersonnel() {
        try {
            const data = await this.getAllDeliveries();
            return { personnel: data.available_delivery_partners || [] };
        } catch (e) {
            return { personnel: [] };
        }
    },

    getAvailableDeliveryPartners(orderId = null, area = "") {
        const params = new URLSearchParams();
        if (orderId !== null && orderId !== undefined && orderId !== "") {
            params.append("order_id", orderId);
        }
        if (area) {
            params.append("area", area);
        }
        const q = params.toString() ? `?${params.toString()}` : "";
        return this.request(`/owner/delivery-partners/available${q}`);
    },

    assignDelivery(orderId, deliveryManId, notes = "") {
        return this.request("/owner/deliveries/assign", {
            method: "POST",
            body: JSON.stringify({ order_id: orderId, delivery_man_id: deliveryManId, notes })
        });
    },

    createDeliveryPartner(partnerData) {
        return this.request("/owner/delivery-partners", {
            method: "POST",
            body: JSON.stringify(partnerData)
        });
    },

    updateDeliveryPartner(partnerId, updateData) {
        return this.request(`/owner/delivery-partners/${partnerId}`, {
            method: "PATCH",
            body: JSON.stringify(updateData)
        });
    },

    // --- Payment APIs ---
    createPaymentOrder(checkoutData) {
        return this.request("/payments/create-order", {
            method: "POST",
            body: JSON.stringify(checkoutData)
        });
    },

    verifyPayment(verifyData) {
        return this.request("/payments/verify", {
            method: "POST",
            body: JSON.stringify(verifyData)
        });
    },

    cancelPayment(checkoutRef, reason = "Payment cancelled by customer") {
        return this.request("/payments/cancel", {
            method: "POST",
            body: JSON.stringify({ checkout_ref: checkoutRef, reason })
        });
    },

    getMyPayments() {
        return this.request("/payments/my");
    },

    cancelCustomerOrder(orderId) {
        return this.request(`/customer/orders/${orderId}/cancel`, {
            method: "POST"
        });
    },

    getOrderReceipt(orderId) {
        return this.request(`/customer/orders/${orderId}/receipt`);
    },

    getWishlist() {
        return this.request("/customer/wishlist");
    },

    addToWishlist(productId) {
        return this.request(`/customer/wishlist/${productId}`, {
            method: "POST"
        });
    },

    removeFromWishlist(productId) {
        return this.request(`/customer/wishlist/${productId}`, {
            method: "DELETE"
        });
    },

    getProductReviews(productId) {
        return this.request(`/customer/products/${productId}/reviews`);
    },

    submitProductReview(productId, rating, comment = "") {
        return this.request(`/customer/products/${productId}/reviews`, {
            method: "POST",
            body: JSON.stringify({ rating, comment })
        });
    },

    getAnalytics() {
        return this.request("/owner/analytics");
    },

    // --- Customer APIs ---
    getCustomerProducts(search = "", category = "") {
        const params = new URLSearchParams();
        if (search) params.append("search", search);
        if (category && category !== "all") params.append("category", category);
        const q = params.toString() ? `?${params.toString()}` : "";
        return this.request(`/customer/products${q}`);
    },

    getCustomerDashboard() {
        return this.request("/customer/dashboard");
    },

    placeOrder(orderData) {
        return this.request("/customer/orders", {
            method: "POST",
            body: JSON.stringify(orderData)
        });
    },

    getMyOrders() {
        return this.request("/customer/my-orders");
    },

    trackOrder(orderNumber) {
        return this.request(`/customer/track/${encodeURIComponent(orderNumber)}`);
    },

    getCustomerProfile() {
        return this.request("/customer/profile");
    },

    updateCustomerProfile(profileData) {
        return this.request("/customer/profile", {
            method: "PUT",
            body: JSON.stringify(profileData)
        });
    },

    // --- Delivery Partner APIs ---
    getDeliveryDashboard() {
        return this.request("/delivery/dashboard");
    },

    getAssignedDeliveries() {
        return this.request("/delivery/assigned");
    },

    updateDeliveryStatus(deliveryId, status, notes = "") {
        return this.request(`/delivery/${deliveryId}/status`, {
            method: "PATCH",
            body: JSON.stringify({ status, notes })
        });
    },

    getDeliveryHistory() {
        return this.request("/delivery/history");
    },

    // --- AI / ML APIs ---
    getDemandPrediction() {
        return this.request("/ai/demand-prediction");
    },

    getInventoryRisks() {
        return this.request("/ai/inventory-risk");
    },

    getProductionPlan() {
        return this.request("/ai/production-plan");
    },

    askAIAssistant(question) {
        return this.request("/ai/assistant", {
            method: "POST",
            body: JSON.stringify({ question })
        });
    }
};

window.API = API;
