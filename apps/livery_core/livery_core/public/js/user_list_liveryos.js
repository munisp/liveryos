// The Users list opens on every user, active or not (Frappe's own list starts filtered to active users,
// which showed as "Filters 1"). The Status column still tells them apart.
if (frappe.listview_settings && frappe.listview_settings.User) {
  frappe.listview_settings.User.filters = [];
}
