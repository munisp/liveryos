// Rides list: colour each ride by where it is in the dispatch lifecycle.
frappe.listview_settings["Livery Ride"] = {
	add_fields: ["status", "incident_flag"],
	get_indicator(doc) {
		if (doc.incident_flag) return [__("Incident"), "red", "incident_flag,=,1"];
		const colours = {
			QUOTED: "orange", ASSIGNED: "blue", EN_ROUTE: "blue", AT_PICKUP: "purple",
			IN_PROGRESS: "purple", COMPLETED: "green", INVOICED: "green", CANCELLED: "gray", NO_SHOW: "red",
		};
		const label = (doc.status || "").replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
		return [__(label), colours[doc.status] || "gray", "status,=," + doc.status];
	},
};
