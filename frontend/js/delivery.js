/**
 * ArtisanOS — Delivery Partner Controller (Ravi Shinde)
 * Handles assigned shipment cards, one-click status transitions,
 * and doorstep fulfillment synchronization.
 */

async function initDeliveryDashboard() {
    const user = Auth.getUser();
    if (user) {
        const greetingEl = document.getElementById("delivPartnerGreeting");
        if (greetingEl) greetingEl.textContent = `Namaste, ${user.name} 🚚`;
    }
    await loadDeliveryData();

    // Live assignment & status sync: poll every 10 seconds when visible
    setInterval(async () => {
        if (document.visibilityState === "visible") {
            await loadDeliveryData();
        }
    }, 10000);
}

async function loadDeliveryData() {
    try {
        const data = await API.getDeliveryDashboard();
        const m = data.metrics;

        // Populate metrics
        const el = (id) => document.getElementById(id);
        if (el("delivMetricAssigned")) el("delivMetricAssigned").textContent = m.total_assigned;
        if (el("delivMetricPickedUp")) el("delivMetricPickedUp").textContent = m.picked_up;
        if (el("delivMetricOutForDeliv")) el("delivMetricOutForDeliv").textContent = m.out_for_delivery;
        if (el("delivMetricDelivered")) el("delivMetricDelivered").textContent = m.delivered;
        if (el("activeDelivCount")) el("activeDelivCount").textContent = data.active_deliveries.length;

        // Render active delivery cards
        renderActiveDeliveries(data.active_deliveries);

        // Load delivery history
        loadDeliveryHistory();
    } catch (err) {
        console.error("Failed to load delivery data:", err);
    }
}

function renderActiveDeliveries(deliveries) {
    const container = document.getElementById("activeDeliveriesContainer");
    if (!container) return;

    if (deliveries.length === 0) {
        container.innerHTML = `
            <div class="empty-state" style="padding: 40px; text-align: center; background: #ffffff; border-radius: var(--radius-md);">
                <div style="font-size: 36px; margin-bottom: 8px;">🎉</div>
                <p><strong>All assigned deliveries completed!</strong></p>
                <p style="font-size: 13px; color: var(--text-muted);">Check back once Bhanudas finishes crafting more pairs on the workbench.</p>
            </div>
        `;
        return;
    }

    container.innerHTML = deliveries.map(d => {
        let cardStatusClass = "assigned";
        if (d.status === "Out for Delivery") cardStatusClass = "out-for-delivery";
        if (d.status === "Delivered") cardStatusClass = "delivered";

        return `
            <div class="delivery-task-card ${cardStatusClass}">
                <div class="delivery-task-header">
                    <div>
                        <span style="font-size: 12px; font-weight: 700; color: var(--accent-gold); letter-spacing: 0.5px;">DELIVERY #${d.delivery_code}</span>
                        <h3 style="margin: 4px 0; color: var(--leather-dark); font-size: 17px;">
                            ${escapeHtml(d.product_name)} (Size ${d.size}, ${d.quantity} pair${d.quantity > 1 ? 's' : ''})
                        </h3>
                        <div style="font-size: 13px; color: var(--text-muted);">Linked Order: #${d.order_number} | Assigned: ${d.assigned_at}</div>
                    </div>
                    <span class="badge ${getBadgeClass(d.status)}">${getStatusIcon(d.status)} ${d.status}</span>
                </div>

                <div style="background: #faf6f2; padding: 12px 14px; border-radius: var(--radius-sm); border: 1px solid var(--border-color); font-size: 13px;">
                    <div><strong>Customer:</strong> ${escapeHtml(d.customer_name)} &bull; 📞 <a href="tel:${d.customer_phone}" style="color: var(--primary-hover); font-weight: 600;">${d.customer_phone || "Contact via Workshop"}</a></div>
                    <div style="margin-top: 4px;"><strong>Destination:</strong> 📍 ${escapeHtml(d.delivery_address)}</div>
                    <div style="margin-top: 6px;">
                        ${d.payment_status === "COD"
                            ? `<span class="badge badge-pending">💵 Collect ₹${Number(d.total_amount || 0).toLocaleString("en-IN")} (COD)</span>`
                            : `<span class="badge badge-completed">✅ Prepaid Online — Do not collect cash</span>`}
                    </div>
                    ${d.notes ? `<div style="margin-top: 4px; color: var(--text-muted); font-style: italic;">Note: ${escapeHtml(d.notes)}</div>` : ''}
                </div>

                <div class="delivery-actions-bar">
                    ${d.status === "Assigned" ? `
                        <button type="button" class="btn-delivery-action btn-pickup" onclick="transitionDeliveryStatus(${d.id}, 'Picked Up')">
                            📦 Pick Up from Bhanudas Workshop
                        </button>
                    ` : ''}

                    ${d.status === "Picked Up" || d.status === "Accepted" ? `
                        <button type="button" class="btn-delivery-action btn-out-delivery" onclick="transitionDeliveryStatus(${d.id}, 'Out for Delivery')">
                            🚚 Start Delivery (Out for Delivery)
                        </button>
                    ` : ''}

                    ${d.status === "Out for Delivery" ? `
                        <button type="button" class="btn-delivery-action btn-delivered-done" onclick="transitionDeliveryStatus(${d.id}, 'Delivered')">
                            ✅ Confirm Doorstep Delivery to Customer
                        </button>
                    ` : ''}
                </div>
            </div>
        `;
    }).join("");
}

async function transitionDeliveryStatus(deliveryId, newStatus) {
    try {
        const res = await API.updateDeliveryStatus(deliveryId, newStatus);
        const codeLabel = res && res.delivery_code ? res.delivery_code : deliveryId;
        showDeliveryAlert(`Delivery #${codeLabel} updated to '${newStatus}'. Customer & Owner notified.`, "success");
        await loadDeliveryData();
    } catch (err) {
        showDeliveryAlert(err.message || "Failed to update delivery status.", "error");
    }
}

async function loadDeliveryHistory() {
    try {
        const history = await API.getDeliveryHistory();
        const tbody = document.getElementById("delivHistoryTbody");
        if (!tbody) return;

        tbody.innerHTML = "";
        if (history.length === 0) {
            tbody.innerHTML = `<tr><td colspan="6" class="empty-state">No completed deliveries yet.</td></tr>`;
            return;
        }

        history.forEach(item => {
            const tr = document.createElement("tr");
            const sizeQty = item.size
                ? `Size ${escapeHtml(String(item.size))}, ${item.quantity || 1} pair${(item.quantity || 1) > 1 ? 's' : ''}`
                : "";
            tr.innerHTML = `
                <td><strong>#${escapeHtml(item.delivery_code)}</strong></td>
                <td>#${escapeHtml(item.order_number)}</td>
                <td>
                    ${escapeHtml(item.product_name)}
                    ${sizeQty ? `<br><small style="color: var(--text-muted);">${sizeQty}</small>` : ''}
                </td>
                <td>
                    ${escapeHtml(item.customer_name)}
                    ${item.customer_phone ? `<br><small style="color: var(--text-muted);">📞 ${escapeHtml(item.customer_phone)}</small>` : ''}
                </td>
                <td><small>${escapeHtml(item.delivery_address)}</small></td>
                <td>${item.delivered_at}</td>
            `;
            tbody.appendChild(tr);
        });
    } catch (err) {
        console.error("Error loading delivery history:", err);
    }
}

function switchDeliveryTab(tab) {
    const activeBtn = document.getElementById("tabActiveDelivBtn");
    const histBtn = document.getElementById("tabHistoryDelivBtn");
    const activeContent = document.getElementById("tabActiveDelivContent");
    const histContent = document.getElementById("tabHistoryDelivContent");

    if (tab === "active") {
        activeBtn.classList.add("active");
        histBtn.classList.remove("active");
        activeContent.style.display = "block";
        histContent.style.display = "none";
    } else {
        activeBtn.classList.remove("active");
        histBtn.classList.add("active");
        activeContent.style.display = "none";
        histContent.style.display = "block";
    }
}

function showDeliveryAlert(message, type = "success") {
    const box = document.getElementById("delivAlert");
    if (!box) return;
    box.className = `alert-box alert-${type}`;
    box.innerHTML = `<span>${message}</span>`;
    box.style.display = "flex";
    setTimeout(() => { box.style.display = "none"; }, 4000);
}

function getBadgeClass(status) {
    switch (status) {
        case "Assigned": return "badge-pending";
        case "Accepted": case "Picked Up": return "badge-production";
        case "Out for Delivery": return "badge-production";
        case "Delivered": return "badge-completed";
        default: return "badge-pending";
    }
}

function getStatusIcon(status) {
    switch (status) {
        case "Assigned": return "📋";
        case "Picked Up": return "📦";
        case "Out for Delivery": return "🚚";
        case "Delivered": return "✅";
        default: return "📌";
    }
}

function escapeHtml(text) {
    if (typeof text !== "string") return text;
    return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
