/**
 * ArtisanOS — Owner / Artisan Controller (Bhanudas)
 * Connects the executive dashboard and owner modules with the live FastAPI backend.
 */

async function loadOwnerDashboard() {
    try {
        const data = await API.getOwnerDashboard();
        const m = data.metrics;

        // Populate KPIs
        const el = (id) => document.getElementById(id);
        if (el("metricTodayOrders")) el("metricTodayOrders").textContent = m.today_orders;
        if (el("metricPendingOrders")) el("metricPendingOrders").textContent = m.pending_orders;
        if (el("metricProductionOrders")) el("metricProductionOrders").textContent = m.in_production;
        if (el("metricCompletedOrders")) el("metricCompletedOrders").textContent = m.completed_orders;
        if (el("metricLowStock")) el("metricLowStock").textContent = m.low_stock_materials;
        if (el("metricActiveDeliveries")) el("metricActiveDeliveries").textContent = m.active_deliveries;
        if (el("metricRevenue")) el("metricRevenue").textContent = `₹${m.revenue.toLocaleString("en-IN")}`;

        // Render Incoming Customer Orders Awaiting Review
        const incomingContainer = el("dashIncomingContainer");
        const pendingOrders = data.pending_review_orders || (data.recent_orders || []).filter(o => o.status === "Pending");

        if (incomingContainer) {
            if (pendingOrders.length === 0) {
                incomingContainer.innerHTML = `
                    <div style="text-align: center; padding: 20px; color: var(--text-muted);">
                        <strong style="color: var(--status-comp-text);">All Caught Up.</strong> No customer orders currently awaiting review.
                    </div>
                `;
            } else {
                incomingContainer.innerHTML = pendingOrders.map(order => `
                    <div class="incoming-order-card">
                        <div>
                            <div style="display: flex; align-items: center; gap: 8px; margin-bottom: 4px; flex-wrap: wrap;">
                                <strong style="color: var(--espresso); font-size: 15px;">#${order.order_number}</strong>
                                <span class="badge badge-pending">New Order</span>
                                <span class="badge ${order.payment_status === 'Paid' ? 'badge-completed' : order.payment_status === 'COD' ? 'badge-pending' : 'badge-cancelled'}">${order.payment_status === 'Paid' ? 'Paid' : order.payment_status === 'COD' ? 'COD' : escapeHtml(order.payment_status || 'Pending')}</span>
                            </div>
                            <div style="font-size: 15px; font-weight: 600; color: var(--espresso);">
                                ${escapeHtml(order.product_name)} (Size ${order.size}, ${order.quantity} pr)
                            </div>
                            <div style="font-size: 13px; color: var(--text-muted); margin-top: 2px;">
                                Customer: <strong>${escapeHtml(order.customer_name)}</strong> &bull; Total: <strong>₹${order.total_amount}</strong>
                            </div>
                            <div style="font-size: 12px; color: var(--text-muted); margin-top: 2px;">
                                Address: ${escapeHtml(order.delivery_address || 'Workshop Pickup')}
                            </div>
                            ${order.customer_note ? `<div style="font-size: 12px; color: var(--espresso); margin-top: 4px; background: var(--bg-subtle); padding: 4px 8px; border-radius: 4px;"><strong>Fit / Gift Note:</strong> ${escapeHtml(order.customer_note)}</div>` : ''}
                        </div>
                        <div style="display: flex; gap: 8px;">
                            <button type="button" class="btn-accept-order" onclick="acceptCustomerOrder(${order.id}, '${escapeHtml(order.order_number)}')">
                                Accept &amp; Craft
                            </button>
                            <button type="button" class="btn-reject-order" onclick="rejectCustomerOrder(${order.id}, '${escapeHtml(order.order_number)}')">
                                Reject
                            </button>
                        </div>
                    </div>
                `).join("");
            }
        }

        // Populate Recent Orders Table
        const tbody = el("dashOrdersTbody");
        if (tbody) {
            tbody.innerHTML = "";
            const orders = data.recent_orders || [];

            if (orders.length === 0) {
                tbody.innerHTML = `<tr><td colspan="8" class="empty-state">No orders registered yet.</td></tr>`;
                return;
            }

            orders.forEach(order => {
                const tr = document.createElement("tr");
                const dateStr = order.created_at ? new Date(order.created_at).toLocaleDateString("en-IN", { day: "2-digit", month: "short" }) : "—";
                
                tr.innerHTML = `
                    <td><strong>#${order.order_number}</strong></td>
                    <td>${escapeHtml(order.customer_name)}</td>
                    <td>${escapeHtml(order.product_name)}</td>
                    <td>Size ${order.size} (${order.quantity} pr)</td>
                    <td>
                        <strong>₹${order.total_amount}</strong><br>
                        <small style="font-weight: 600; color: ${order.payment_status === 'Paid' ? 'var(--status-comp-text)' : order.payment_status === 'COD' ? 'var(--status-pending-text)' : 'var(--status-canc-text)'};">
                            ${order.payment_status === 'Paid' ? 'Paid' : order.payment_status === 'COD' ? 'COD' : escapeHtml(order.payment_status || 'Pending')}
                        </small>
                        ${order.refund_status === 'Refund_Pending' ? `<br><span class="badge badge-pending" style="font-size:10px; padding:2px 6px; margin-top:2px;">Refund Pending</span>` : order.refund_status === 'Refunded' ? `<br><span class="badge badge-completed" style="font-size:10px; padding:2px 6px; margin-top:2px;">Refunded</span>` : ''}
                    </td>
                    <td>
                        <span class="badge ${getBadgeClass(order.status)}">${escapeHtml(order.status)}</span>
                    </td>
                    <td>
                        ${order.status === 'Pending' ? `
                            <div style="display: flex; gap: 6px;">
                                <button type="button" class="btn btn-primary" style="font-size: 11px; padding: 5px 10px;"
                                    onclick="acceptCustomerOrder(${order.id}, '${escapeHtml(order.order_number)}')">
                                    Accept
                                </button>
                                <button type="button" class="btn-reject-order" style="font-size: 11px; padding: 5px 10px;"
                                    onclick="rejectCustomerOrder(${order.id}, '${escapeHtml(order.order_number)}')">
                                    Reject
                                </button>
                            </div>
                        ` : `
                            <select class="table-status-select" onchange="quickUpdateOrderStatus(${order.id}, this.value)">
                                <option value="Confirmed" ${order.status === "Confirmed" ? "selected" : ""}>Confirmed</option>
                                <option value="In Production" ${order.status === "In Production" ? "selected" : ""}>In Production</option>
                                <option value="Ready for Dispatch" ${order.status === "Ready for Dispatch" ? "selected" : ""}>Ready for Dispatch</option>
                                <option value="Assigned to Delivery" ${order.status === "Assigned to Delivery" ? "selected" : ""}>Assigned to Delivery</option>
                                <option value="Out for Delivery" ${order.status === "Out for Delivery" ? "selected" : ""}>Out for Delivery</option>
                                <option value="Delivered" ${order.status === "Delivered" ? "selected" : ""}>Delivered</option>
                                <option value="Cancelled" ${order.status === "Cancelled" ? "selected" : ""}>Cancelled</option>
                            </select>
                        `}
                    </td>
                    <td>${dateStr}</td>
                `;
                tbody.appendChild(tr);
            });
        }
    } catch (err) {
        console.error("Failed to load owner dashboard:", err);
    }
}

async function acceptCustomerOrder(orderId, orderNum) {
    try {
        await API.acceptOrder(orderId);
        showOwnerAlert(`Order #${orderNum} accepted! Added to workbench crafting queue.`, "success");
        await loadOwnerDashboard();
    } catch (err) {
        showOwnerAlert(err.message || "Failed to accept order.", "error");
    }
}

async function rejectCustomerOrder(orderId, orderNum) {
    if (!confirm(`Are you sure you want to reject customer order #${orderNum}?`)) return;
    try {
        await API.rejectOrder(orderId);
        showOwnerAlert(`Order #${orderNum} rejected/cancelled.`, "info");
        await loadOwnerDashboard();
    } catch (err) {
        showOwnerAlert(err.message || "Failed to reject order.", "error");
    }
}

async function quickUpdateOrderStatus(orderId, newStatus) {
    try {
        await API.updateOrderStatus(orderId, newStatus);
        showOwnerAlert(`Order status updated to '${newStatus}'.`, "success");
        loadOwnerDashboard();
    } catch (err) {
        showOwnerAlert(err.message || "Failed to update order status.", "error");
    }
}

async function loadAIInsights() {
    try {
        // 1. Demand Prediction
        const demand = await API.getDemandPrediction();
        const demandEl = document.getElementById("aiDemandInsight");
        if (demandEl && demand.forecast && demand.forecast.length > 0) {
            const top = demand.forecast[0];
            demandEl.innerHTML = `
                <strong>${top.product_name}</strong>: Projected demand of <strong>${top.predicted_next_week_demand} pairs</strong> next week (${top.trend} trend, ${top.confidence_score} confidence).
                <div style="margin-top: 4px; font-size: 12px; color: var(--text-muted);">${top.recommendation}</div>
            `;
        }

        // 2. Inventory Risks
        const inv = await API.getInventoryRisks();
        const invEl = document.getElementById("aiInventoryInsight");
        if (invEl) {
            if (inv.critical_count > 0) {
                const crit = inv.risks.filter(r => r.is_critical);
                invEl.innerHTML = `
                    <span style="color: var(--status-canc-text); font-weight: 700;">${inv.critical_count} item(s) require attention:</span>
                    ${crit.map(c => `${c.material_name} (${c.current_stock} ${c.unit})`).join(", ")}.
                    <div style="margin-top: 4px; font-size: 12px; color: var(--text-muted);">${crit[0].action_recommendation}</div>
                `;
            } else {
                invEl.innerHTML = `<span style="color: var(--status-comp-text); font-weight: 600;">All materials healthy.</span> Buff leather and soles are sufficient for all pending pairs.`;
            }
        }

        // 3. Production Planning
        const prod = await API.getProductionPlan();
        const prodEl = document.getElementById("aiProductionInsight");
        if (prodEl) {
            if (prod.plan && prod.plan.length > 0) {
                const top = prod.plan[0];
                prodEl.innerHTML = `
                    Prioritize <strong>#${top.order_number}</strong> (${top.customer_name} - ${top.product_name}).
                    <div style="margin-top: 4px; font-size: 12px; color: var(--text-muted);">${top.recommended_action}</div>
                `;
            } else {
                prodEl.innerHTML = `No pending crafting backlogs on the workbench right now.`;
            }
        }
    } catch (err) {
        console.warn("AI insights fetch warning:", err);
    }
}

async function askAssistant() {
    const input = document.getElementById("aiAssistantInput");
    const resBox = document.getElementById("aiAssistantResponse");
    const query = input ? input.value.trim() : "";

    if (!query) return;

    resBox.style.display = "block";
    resBox.textContent = "Bhanudas's AI Assistant is analyzing live workshop data...";

    try {
        const response = await API.askAIAssistant(query);
        resBox.textContent = response.answer;
        input.value = "";
    } catch (err) {
        resBox.textContent = "Sorry Bhanudas ji, unable to process question right now.";
    }
}

function showOwnerAlert(message, type = "success") {
    const box = document.getElementById("ownerAlert");
    if (!box) return;
    box.className = `alert-box alert-${type}`;
    box.textContent = String(message || "");
    box.style.display = "flex";
    setTimeout(() => { box.style.display = "none"; }, 4000);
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

function getStatusIcon(status) {
    switch (status) {
        case "Pending": return "⏳";
        case "Confirmed": return "👍";
        case "In Production": return "🔨";
        case "Ready for Dispatch": return "📦";
        case "Assigned to Delivery": return "🛵";
        case "Out for Delivery": return "🚚";
        case "Completed": case "Delivered": return "✅";
        case "Cancelled": return "❌";
        default: return "📌";
    }
}

function escapeHtml(text) {
    if (typeof text !== "string") return String(text ?? "");
    return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
