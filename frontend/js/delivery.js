/**
 * Sanand Kolhapuri Footwear — Delivery Partner Controller
 * Handles assigned shipment acceptance/rejection, pickup, out-for-delivery,
 * and doorstep fulfillment synchronization with the Kolhapur workshop.
 */

async function initDeliveryDashboard() {
    const user = Auth.getUser();
    if (user) {
        const greetingEl = document.getElementById("delivPartnerGreeting");
        if (greetingEl) greetingEl.textContent = `Namaste, ${user.name}`;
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

        const el = (id) => document.getElementById(id);
        if (el("delivMetricAssigned")) el("delivMetricAssigned").textContent = m.total_assigned;
        if (el("delivMetricPickedUp")) el("delivMetricPickedUp").textContent = m.picked_up;
        if (el("delivMetricOutForDeliv")) el("delivMetricOutForDeliv").textContent = m.out_for_delivery;
        if (el("delivMetricDelivered")) el("delivMetricDelivered").textContent = m.delivered;
        if (el("activeDelivCount")) el("activeDelivCount").textContent = data.active_deliveries.length;

        renderActiveDeliveries(data.active_deliveries);
        loadDeliveryHistory();
    } catch (err) {
        console.error("Failed to load delivery data:", err);
        showDeliveryAlert(err.message || "Unable to load deliveries right now.", "error");
    }
}

function renderActiveDeliveries(deliveries) {
    const container = document.getElementById("activeDeliveriesContainer");
    if (!container) return;

    if (!deliveries.length) {
        container.innerHTML = `
            <div class="empty-state" style="padding: 44px 20px; text-align: center; background: var(--bg-surface); border: 1px solid var(--border-card); border-radius: var(--radius-md);">
                <p style="font-family: var(--font-display); font-size: 22px; color: var(--espresso); margin: 0 0 6px 0;">All Caught Up</p>
                <p style="font-size: 13.5px; color: var(--text-muted); margin: 0;">No active deliveries are currently assigned to you. Check back when the workshop dispatches new pairs.</p>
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
                        <span style="font-size: 11px; font-weight: 700; color: var(--brass-deep); letter-spacing: 0.1em; text-transform: uppercase;">Delivery #${escapeHtml(d.delivery_code)}</span>
                        <h3 style="margin: 4px 0; color: var(--espresso); font-size: 19px;">
                            ${escapeHtml(d.product_name)} (UK ${escapeHtml(String(d.size))}, ${d.quantity} pair${d.quantity > 1 ? 's' : ''})
                        </h3>
                        <div style="font-size: 12.5px; color: var(--text-muted);">Order #${escapeHtml(d.order_number)} &middot; Assigned ${escapeHtml(d.assigned_at)}</div>
                    </div>
                    <span class="badge ${getBadgeClass(d.status)}">${escapeHtml(d.status)}</span>
                </div>

                <div style="background: var(--linen-soft); padding: 14px 16px; border-radius: var(--radius-sm); border: 1px solid var(--border-color); font-size: 13px; line-height: 1.55;">
                    <div><strong>Pickup:</strong> Sanand Kolhapuri Workshop, Kolhapur</div>
                    <div style="margin-top: 4px;"><strong>Customer:</strong> ${escapeHtml(d.customer_name)} &middot; ${d.customer_phone ? `<a href="tel:${escapeHtml(d.customer_phone)}" style="color: var(--leather); font-weight: 600;">${escapeHtml(d.customer_phone)}</a>` : "Contact via Workshop"}</div>
                    <div style="margin-top: 4px;"><strong>Delivery Address:</strong> ${escapeHtml(d.delivery_address)}</div>
                    <div style="margin-top: 8px;">
                        ${d.payment_status === "COD"
                            ? `<span class="badge badge-pending">Collect ₹${Number(d.total_amount || 0).toLocaleString("en-IN")} (COD)</span>`
                            : d.payment_status === "Paid"
                                ? `<span class="badge badge-completed">Prepaid Online — Do not collect cash</span>`
                                : `<span class="badge badge-cancelled">Payment ${escapeHtml(d.payment_status || "Pending")} — Confirm with Workshop</span>`}
                    </div>
                    ${d.notes ? `<div style="margin-top: 6px; color: var(--text-secondary); font-style: italic;">Note: ${escapeHtml(d.notes)}</div>` : ''}
                </div>

                <div class="delivery-actions-bar">
                    ${d.status === "Assigned" ? `
                        <button type="button" class="btn-delivery-action btn-delivered-done" onclick="transitionDeliveryStatus(${d.id}, 'Accepted')">
                            Accept Assignment
                        </button>
                        <button type="button" class="btn-delivery-action btn-pickup" onclick="transitionDeliveryStatus(${d.id}, 'Picked Up')">
                            Confirm Pickup
                        </button>
                        <button type="button" class="btn-delivery-action btn-reject-order" onclick="rejectAssignment(${d.id}, '${escapeHtml(d.delivery_code)}')">
                            Reject Assignment
                        </button>
                    ` : ''}

                    ${d.status === "Accepted" ? `
                        <button type="button" class="btn-delivery-action btn-pickup" onclick="transitionDeliveryStatus(${d.id}, 'Picked Up')">
                            Confirm Workshop Pickup
                        </button>
                    ` : ''}

                    ${d.status === "Picked Up" ? `
                        <button type="button" class="btn-delivery-action btn-out-delivery" onclick="transitionDeliveryStatus(${d.id}, 'Out for Delivery')">
                            Mark Out for Delivery
                        </button>
                    ` : ''}

                    ${d.status === "Out for Delivery" ? `
                        <button type="button" class="btn-delivery-action btn-delivered-done" onclick="transitionDeliveryStatus(${d.id}, 'Delivered')">
                            Confirm Delivered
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
        showDeliveryAlert(`Delivery #${codeLabel} updated to '${newStatus}'. Customer & workshop notified.`, "success");
        await loadDeliveryData();
    } catch (err) {
        showDeliveryAlert(err.message || "Failed to update delivery status.", "error");
    }
}

async function rejectAssignment(deliveryId, deliveryCode) {
    const reason = prompt(`Reject delivery #${deliveryCode}? Enter optional reason for Bhanudas's workshop:`, "");
    if (reason === null) return;
    try {
        const res = await API.rejectDelivery(deliveryId, reason.trim() || "Unavailable for this route");
        showDeliveryAlert(res.message || `Delivery #${deliveryCode} rejected and returned for reassignment.`, "info");
        await loadDeliveryData();
    } catch (err) {
        showDeliveryAlert(err.message || "Failed to reject delivery assignment.", "error");
    }
}

async function loadDeliveryHistory() {
    try {
        const history = await API.getDeliveryHistory();
        const tbody = document.getElementById("delivHistoryTbody");
        if (!tbody) return;

        tbody.innerHTML = "";
        if (!history.length) {
            tbody.innerHTML = `<tr><td colspan="6" class="empty-state">No completed deliveries yet.</td></tr>`;
            return;
        }

        history.forEach(item => {
            const tr = document.createElement("tr");
            const sizeQty = item.size
                ? `UK ${escapeHtml(String(item.size))}, ${item.quantity || 1} pair${(item.quantity || 1) > 1 ? 's' : ''}`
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
                    ${item.customer_phone ? `<br><small style="color: var(--text-muted);">${escapeHtml(item.customer_phone)}</small>` : ''}
                </td>
                <td><small>${escapeHtml(item.delivery_address)}</small></td>
                <td>${escapeHtml(item.delivered_at)}</td>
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
    box.textContent = message;
    box.style.display = "flex";
    setTimeout(() => { box.style.display = "none"; }, 4500);
}

function getBadgeClass(status) {
    switch (status) {
        case "Assigned": return "badge-pending";
        case "Accepted": case "Picked Up": case "Out for Delivery": return "badge-production";
        case "Delivered": return "badge-completed";
        default: return "badge-pending";
    }
}

function escapeHtml(text) {
    if (typeof text !== "string") return String(text ?? "");
    return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
