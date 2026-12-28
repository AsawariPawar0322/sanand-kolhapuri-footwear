// Automated Test Suite for ArtisanOS Module 1: Order Management
const fs = require('fs');
const assert = require('assert');

// Mock localStorage for Node environment
class MockLocalStorage {
    constructor() {
        this.store = {};
    }
    getItem(key) {
        return this.store[key] || null;
    }
    setItem(key, value) {
        this.store[key] = String(value);
    }
    removeItem(key) {
        delete this.store[key];
    }
    clear() {
        this.store = {};
    }
}

global.localStorage = new MockLocalStorage();

console.log("=== Running ArtisanOS Module 1 Test Suite ===\n");

// Read script.js content
const scriptContent = fs.readFileSync('script.js', 'utf8');

// Execute script in global context
eval(scriptContent);

// Test 1: Initialization & Seed Data
console.log("Test 1: Storage Initialization & Seed Data");
initializeOrdersStorage();
let orders = getOrders();
assert.strictEqual(orders.length, 3, "Should have 3 seeded orders initially");
assert.strictEqual(orders[0].id, "ORD-101");
console.log("✓ Initialized successfully with 3 orders:", orders.map(o => o.id).join(", "));

// Test 2: Dynamic Statistics Calculation
console.log("\nTest 2: Dynamic Statistics Calculation");
let pending = orders.filter(o => o.status === "Pending").length;
let production = orders.filter(o => o.status === "In Production").length;
let completed = orders.filter(o => o.status === "Completed").length;
assert.strictEqual(pending, 1, "Pending count should be 1");
assert.strictEqual(production, 1, "Production count should be 1");
assert.strictEqual(completed, 1, "Completed count should be 1");
console.log(`✓ Stats correctly calculated: Total=${orders.length}, Pending=${pending}, In Prod=${production}, Completed=${completed}`);

// Test 3: Add New Order
console.log("\nTest 3: Add New Order");
let newId = generateOrderId(orders);
assert.strictEqual(newId, "ORD-104", "Next order ID should be ORD-104");

const testOrder = {
    id: newId,
    customer: "Vikram Jadhav",
    product: "Handcrafted Kolhapuri Mojari",
    size: "10",
    quantity: 2,
    status: "Pending",
    date: "25 Sep 2026",
    rawDate: new Date().toISOString()
};

orders.unshift(testOrder);
saveOrders(orders);

let reloadedOrders = getOrders();
assert.strictEqual(reloadedOrders.length, 4, "Orders length should be 4 after addition");
assert.strictEqual(reloadedOrders[0].id, "ORD-104");
assert.strictEqual(reloadedOrders[0].customer, "Vikram Jadhav");
console.log("✓ Order added and persisted in localStorage with ID ORD-104");

// Test 4: Update Order without Duplication
console.log("\nTest 4: Update Order without Duplication");
let orderToEdit = reloadedOrders.find(o => o.id === "ORD-104");
assert.ok(orderToEdit, "Order ORD-104 must exist to edit");

orderToEdit.quantity = 5;
orderToEdit.status = "In Production";
saveOrders(reloadedOrders);

let afterUpdate = getOrders();
assert.strictEqual(afterUpdate.length, 4, "Total orders must still be 4 (no duplicates created)");
let updatedOrder = afterUpdate.find(o => o.id === "ORD-104");
assert.strictEqual(updatedOrder.quantity, 5, "Quantity should be updated to 5");
assert.strictEqual(updatedOrder.status, "In Production", "Status should be updated to In Production");
console.log("✓ Order ORD-104 updated cleanly without duplicate creation");

// Test 5: Quick Status Change
console.log("\nTest 5: Quick Status Change");
let targetOrder = afterUpdate.find(o => o.id === "ORD-104");
targetOrder.status = "Completed";
saveOrders(afterUpdate);

let afterStatusChange = getOrders();
let completedOrder = afterStatusChange.find(o => o.id === "ORD-104");
assert.strictEqual(completedOrder.status, "Completed");
let newCompletedCount = afterStatusChange.filter(o => o.status === "Completed").length;
assert.strictEqual(newCompletedCount, 2, "Completed count should now be 2");
console.log("✓ Status changed and statistics automatically updated");

// Test 6: Delete Order
console.log("\nTest 6: Delete Order");
let remainingOrders = afterStatusChange.filter(o => o.id !== "ORD-104");
saveOrders(remainingOrders);

let afterDelete = getOrders();
assert.strictEqual(afterDelete.length, 3, "Orders length should return to 3 after deletion");
assert.strictEqual(afterDelete.find(o => o.id === "ORD-104"), undefined, "ORD-104 should no longer exist");
console.log("✓ Order deleted and removed from localStorage");

// Test 7: Persistence across restarts
console.log("\nTest 7: Persistence across simulated page refresh");
let freshOrders = getOrders();
assert.strictEqual(freshOrders.length, 3);
assert.strictEqual(freshOrders[0].id, "ORD-101");
console.log("✓ Data remains consistent across reloads");

console.log("\n==========================================");
console.log("ALL MODULE 1 UNIT & INTEGRATION TESTS PASSED!");
console.log("==========================================");
