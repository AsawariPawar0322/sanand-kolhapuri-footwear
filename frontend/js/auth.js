/**
 * ArtisanOS — Authentication & Route Guard Module
 * Handles session validation, role enforcement, and header UI setup.
 */

const Auth = {
    // Current user state
    getUser() {
        return API.getCurrentUser();
    },

    getRole() {
        return localStorage.getItem("artisanos_role");
    },

    isAuthenticated() {
        return !!API.getToken() && !!this.getUser();
    },

    // Role-Based Route Protection Guard
    protectRoute(allowedRoles = []) {
        if (!this.isAuthenticated()) {
            console.warn("Unauthenticated user attempting to access protected page. Redirecting to login...");
            const currentPath = window.location.pathname.split("/").pop() || "index.html";
            window.location.href = `login.html?redirect=${encodeURIComponent(currentPath)}`;
            return false;
        }

        const currentRole = this.getRole();
        if (allowedRoles.length > 0 && !allowedRoles.includes(currentRole)) {
            console.warn(`Role '${currentRole}' is not authorized for this page. Required: [${allowedRoles.join(", ")}].`);
            this.redirectToRoleDashboard(currentRole);
            return false;
        }

        // Setup Header User Badge and Logout link
        this.renderHeaderUserInfo();
        return true;
    },

    // Redirect to the appropriate dashboard
    redirectToRoleDashboard(role) {
        if (role === "OWNER") {
            window.location.href = "dashboard-owner.html";
        } else if (role === "CUSTOMER") {
            window.location.href = "dashboard-customer.html";
        } else if (role === "DELIVERY_MAN") {
            window.location.href = "dashboard-delivery.html";
        } else {
            window.location.href = "index.html";
        }
    },

    // Handle Login
    async login(email, password) {
        try {
            const data = await API.login(email, password);
            API.setSession(data.access_token, data.user);
            if (data.user && data.user.role === "CUSTOMER" && window.CartStore) {
                CartStore.mergeGuestIntoUser(data.user.id);
            }
            return data.user;
        } catch (error) {
            console.error("Login failed:", error);
            throw error;
        }
    },

    // Handle Register
    async register(name, email, password, phone = "") {
        try {
            const data = await API.register(name, email, password, phone);
            API.setSession(data.access_token, data.user);
            if (data.user && data.user.role === "CUSTOMER" && window.CartStore) {
                CartStore.mergeGuestIntoUser(data.user.id);
            }
            return data.user;
        } catch (error) {
            console.error("Registration failed:", error);
            throw error;
        }
    },

    // Handle Logout
    logout() {
        API.clearSession();
        window.location.href = "login.html?logged_out=true";
    },

    // Render User Header UI dynamically
    renderHeaderUserInfo() {
        const user = this.getUser();
        if (!user) return;

        const header = document.querySelector("header");
        if (!header) return;

        // Check if user info already rendered
        let userInfoBox = document.getElementById("headerUserInfo");
        if (!userInfoBox) {
            userInfoBox = document.createElement("div");
            userInfoBox.id = "headerUserInfo";
            userInfoBox.className = "header-user-info";
            header.appendChild(userInfoBox);
        }

        let roleBadge = "";
        let roleClass = "";
        if (user.role === "OWNER") {
            roleBadge = "Owner";
            roleClass = "role-owner";
        } else if (user.role === "CUSTOMER") {
            roleBadge = "Customer";
            roleClass = "role-customer";
        } else if (user.role === "DELIVERY_MAN") {
            roleBadge = "Delivery Partner";
            roleClass = "role-delivery";
        }

        const safeName = String(user.name || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");

        userInfoBox.innerHTML = `
            <div class="user-pill ${roleClass}">
                <span class="user-name">${safeName}</span>
                <span class="user-role">${roleBadge}</span>
            </div>
            <button type="button" class="btn-logout" onclick="Auth.logout()" title="Sign Out">
                Sign Out
            </button>
        `;
    }
};

window.Auth = Auth;
