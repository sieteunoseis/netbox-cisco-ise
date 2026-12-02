"""
Views for NetBox Cisco ISE Plugin

Registers custom tabs on Device detail views to show ISE endpoint/NAD info.
Provides settings configuration UI.
"""

import re

from dcim.models import Device
from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.views import View
from netbox.views import generic
from utilities.views import ViewTab, register_model_view

from .ise_client import get_client

# Tab order on object pages; override with PLUGINS_CONFIG["netbox_cisco_ise"]["tab_weight"]
TAB_WEIGHT = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {}).get("tab_weight", 9002)

# Check if netbox_endpoints plugin is installed
try:
    from netbox_endpoints.models import Endpoint

    ENDPOINTS_PLUGIN_INSTALLED = True
except ImportError:
    ENDPOINTS_PLUGIN_INSTALLED = False


def is_valid_mac(value):
    """Check if a value looks like a MAC address."""
    if not value:
        return False
    cleaned = re.sub(r"[:\-\.]", "", value.lower())
    return bool(re.match(r"^[0-9a-f]{12}$", cleaned))


def get_device_mac(device):
    """Get the first valid MAC address from device interfaces."""
    for iface in device.interfaces.all():
        if iface.mac_address and is_valid_mac(str(iface.mac_address)):
            return str(iface.mac_address)
    return None


def get_device_lookup_method(device):
    """
    Determine the lookup method for a device based on configured mappings.

    Returns:
        tuple: (lookup_method, has_required_data)
        - lookup_method: "endpoint", "nad", or None if no mapping matches
        - has_required_data: True if device has the data needed for lookup
    """
    config = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {})
    mappings = config.get("device_mappings", [])

    if not device.device_type:
        return None, False

    # Get device info for matching
    manufacturer = device.device_type.manufacturer
    manufacturer_slug = manufacturer.slug.lower() if manufacturer and manufacturer.slug else ""
    manufacturer_name = manufacturer.name.lower() if manufacturer and manufacturer.name else ""
    device_type_slug = device.device_type.slug.lower() if device.device_type.slug else ""
    device_type_model = device.device_type.model.lower() if device.device_type.model else ""

    # Check each mapping
    for mapping in mappings:
        manufacturer_pattern = mapping.get("manufacturer", "").lower()
        device_type_pattern = mapping.get("device_type", "").lower()
        lookup = mapping.get("lookup", "nad")

        # Check manufacturer match (against both slug and name)
        manufacturer_match = False
        if manufacturer_pattern:
            try:
                if re.search(manufacturer_pattern, manufacturer_slug, re.IGNORECASE) or re.search(
                    manufacturer_pattern, manufacturer_name, re.IGNORECASE
                ):
                    manufacturer_match = True
            except re.error:
                if manufacturer_pattern in manufacturer_slug or manufacturer_pattern in manufacturer_name:
                    manufacturer_match = True

        if not manufacturer_match:
            continue

        # Check device_type match if specified
        if device_type_pattern:
            device_type_match = False
            try:
                if re.search(device_type_pattern, device_type_slug, re.IGNORECASE) or re.search(
                    device_type_pattern, device_type_model, re.IGNORECASE
                ):
                    device_type_match = True
            except re.error:
                if device_type_pattern in device_type_slug or device_type_pattern in device_type_model:
                    device_type_match = True

            if not device_type_match:
                continue

        # Mapping matches! Return lookup type and check if device has required data
        if lookup == "endpoint":
            # Endpoint lookup - requires MAC address
            mac = get_device_mac(device)
            return "endpoint", mac is not None
        else:
            # NAD lookup - requires hostname or IP
            has_hostname = bool(device.name)
            has_ip = device.primary_ip4 is not None or device.primary_ip6 is not None
            return "nad", (has_hostname or has_ip)

    return None, False


def should_show_ise_tab(device):
    """
    Determine if the ISE tab should be visible for this device.

    Shows tab if device matches any configured device_mapping and has
    the required data for the lookup method.
    """
    lookup_method, has_data = get_device_lookup_method(device)
    return lookup_method is not None and has_data


@register_model_view(Device, name="cisco_ise", path="cisco-ise")
class DeviceISEView(generic.ObjectView):
    """Display Cisco ISE endpoint/NAD details for a Device with async loading."""

    queryset = Device.objects.all()
    template_name = "netbox_cisco_ise/device_tab.html"

    tab = ViewTab(
        label="Cisco ISE",
        weight=TAB_WEIGHT,
        permission="dcim.view_device",
        hide_if_empty=False,
        visible=should_show_ise_tab,
    )

    def get(self, request, pk):
        """Render initial tab with loading spinner - content loads via htmx."""
        device = Device.objects.get(pk=pk)
        return render(
            request,
            self.template_name,
            {
                "object": device,
                "tab": self.tab,
                "loading": True,
            },
        )


class DeviceISEContentView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """HTMX endpoint that returns ISE content for async loading."""

    permission_required = "dcim.view_device"

    def get(self, request, pk):
        """Fetch ISE data and return HTML content."""
        device = Device.objects.select_related("device_type__manufacturer").prefetch_related("interfaces").get(pk=pk)

        client = get_client()
        config = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {})

        ise_data = {}
        session_data = {}
        error = None

        if not client:
            error = "Cisco ISE not configured. Configure the plugin in NetBox settings."
        else:
            lookup_method, has_data = get_device_lookup_method(device)

            if lookup_method == "endpoint":
                # Endpoint lookup by MAC address
                mac_address = get_device_mac(device)
                if mac_address:
                    ise_data = client.get_endpoint_by_mac(mac_address)
                    if "error" not in ise_data:
                        # Also get session data for connected endpoints
                        session_data = client.get_active_session_by_mac(mac_address)
                        if "error" in session_data and session_data.get("connected") is False:
                            # Not connected is fine, just no active session
                            pass
                    else:
                        error = ise_data.get("error")
                        ise_data = {}
                else:
                    error = "No MAC address found on device interfaces."

            elif lookup_method == "nad":
                # NAD lookup - try IP first, then hostname
                management_ip = None
                if device.primary_ip4:
                    management_ip = str(device.primary_ip4.address.ip)
                elif device.primary_ip6:
                    management_ip = str(device.primary_ip6.address.ip)

                if management_ip:
                    ise_data = client.get_network_device_by_ip(management_ip)

                # If IP lookup failed or no IP, try hostname
                # Use VC name for virtual chassis members (original hostname)
                lookup_hostname = device.virtual_chassis.name if device.virtual_chassis else device.name
                if ("error" in ise_data or not ise_data) and lookup_hostname:
                    ise_data = client.get_network_device_by_name(lookup_hostname)

                if "error" in ise_data:
                    error = ise_data.get("error")
                    ise_data = {}
            else:
                error = "Device doesn't match any configured device_mappings."

        # Get ISE URL for external links
        ise_url = config.get("ise_url", "").rstrip("/")

        # Choose template based on lookup type
        if ise_data.get("is_nad"):
            template = "netbox_cisco_ise/nad_tab_content.html"
        else:
            template = "netbox_cisco_ise/endpoint_tab_content.html"

        return HttpResponse(
            render_to_string(
                template,
                {
                    "object": device,
                    "ise_data": ise_data,
                    "session_data": session_data,
                    "error": error,
                    "ise_url": ise_url,
                },
                request=request,
            )
        )


class ISESettingsView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """View for displaying ISE plugin settings."""

    permission_required = "netbox_cisco_ise.configure_ciscoise"
    template_name = "netbox_cisco_ise/settings.html"

    def get(self, request):
        """Display current configuration."""
        config = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {})

        # Mask password for display
        display_config = config.copy()
        if display_config.get("ise_password"):
            display_config["ise_password"] = "********"

        return render(
            request,
            self.template_name,
            {
                "config": display_config,
            },
        )


class ISESyncView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """NAD sync dashboard shell; the report loads via htmx because the ISE pull takes a while."""

    permission_required = "dcim.view_device"

    def get(self, request):
        return render(request, "netbox_cisco_ise/sync.html", {"refresh": bool(request.GET.get("refresh"))})


class ISESyncContentView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """HTMX endpoint: build (or read cached) ISE <-> NetBox NAD diff."""

    permission_required = "dcim.view_device"

    def get(self, request):
        from .sync import get_report, get_sync_settings

        client = get_client()
        context = {
            "settings": get_sync_settings(),
            "ise_url": settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {}).get("ise_url", "").rstrip("/"),
        }
        if not client:
            context["error"] = "Cisco ISE not configured. Configure the plugin in NetBox settings."
        else:
            try:
                context["report"] = get_report(client, refresh=bool(request.GET.get("refresh")))
            except RuntimeError as e:
                context["error"] = str(e)
        return HttpResponse(render_to_string("netbox_cisco_ise/sync_content.html", context, request=request))


class TestConnectionView(View):
    """Test connection to ISE API."""

    def post(self, request):
        """Test ISE connection and return result."""
        client = get_client()
        if not client:
            return JsonResponse(
                {"success": False, "error": "ISE not configured"},
                status=400,
            )

        result = client.test_connection()
        if not result.get("success"):
            return JsonResponse(result, status=400)

        return JsonResponse(result)


# Endpoint-specific functions for netbox_endpoints plugin
def should_show_ise_tab_endpoint(endpoint):
    """
    Determine if the ISE tab should be visible for this endpoint.

    Shows tab if endpoint has a MAC address and matches configured endpoint_mappings
    (or if endpoint_mappings is empty, show for all endpoints with MAC).
    """
    if not ENDPOINTS_PLUGIN_INSTALLED:
        return False

    # Must have MAC address for ISE lookup
    if not endpoint.mac_address:
        return False

    config = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {})
    mappings = config.get("endpoint_mappings", [])

    # If no mappings configured, show for all endpoints with MAC
    if not mappings:
        return True

    # Check if endpoint matches any mapping
    if not endpoint.endpoint_type:
        return False

    manufacturer = endpoint.endpoint_type.manufacturer
    manufacturer_slug = manufacturer.slug.lower() if manufacturer and manufacturer.slug else ""
    manufacturer_name = manufacturer.name.lower() if manufacturer and manufacturer.name else ""
    endpoint_type_slug = endpoint.endpoint_type.slug.lower() if endpoint.endpoint_type.slug else ""
    endpoint_type_model = endpoint.endpoint_type.model.lower() if endpoint.endpoint_type.model else ""

    for mapping in mappings:
        manufacturer_pattern = mapping.get("manufacturer", "").lower()
        endpoint_type_pattern = mapping.get("endpoint_type", "").lower()

        # Check manufacturer match
        manufacturer_match = False
        if manufacturer_pattern:
            try:
                if re.search(manufacturer_pattern, manufacturer_slug, re.IGNORECASE) or re.search(
                    manufacturer_pattern, manufacturer_name, re.IGNORECASE
                ):
                    manufacturer_match = True
            except re.error:
                if manufacturer_pattern in manufacturer_slug or manufacturer_pattern in manufacturer_name:
                    manufacturer_match = True

        if not manufacturer_match:
            continue

        # Check endpoint_type match if specified
        if endpoint_type_pattern:
            endpoint_type_match = False
            try:
                if re.search(endpoint_type_pattern, endpoint_type_slug, re.IGNORECASE) or re.search(
                    endpoint_type_pattern, endpoint_type_model, re.IGNORECASE
                ):
                    endpoint_type_match = True
            except re.error:
                if endpoint_type_pattern in endpoint_type_slug or endpoint_type_pattern in endpoint_type_model:
                    endpoint_type_match = True

            if not endpoint_type_match:
                continue

        # Mapping matches
        return True

    return False


# Endpoint views - only available if netbox_endpoints is installed
if ENDPOINTS_PLUGIN_INSTALLED:

    class EndpointISEContentView(LoginRequiredMixin, PermissionRequiredMixin, View):
        """HTMX endpoint that returns ISE content for netbox Endpoint async loading."""

        permission_required = "netbox_endpoints.view_endpoint"

        def get(self, request, pk):
            """Fetch ISE data and return HTML content."""
            endpoint = Endpoint.objects.select_related("endpoint_type__manufacturer").get(pk=pk)

            client = get_client()
            config = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {})

            ise_data = {}
            session_data = {}
            error = None

            if not client:
                error = "Cisco ISE not configured. Configure the plugin in NetBox settings."
            elif not endpoint.mac_address:
                error = "No MAC address configured for this endpoint."
            else:
                # Endpoint lookup by MAC address
                mac_address = str(endpoint.mac_address)
                ise_data = client.get_endpoint_by_mac(mac_address)
                if "error" not in ise_data:
                    # Also get session data for connected endpoints
                    session_data = client.get_active_session_by_mac(mac_address)
                    if "error" in session_data and session_data.get("connected") is False:
                        # Not connected is fine, just no active session
                        pass
                else:
                    error = ise_data.get("error")
                    ise_data = {}

            # Get ISE URL for external links
            ise_url = config.get("ise_url", "").rstrip("/")

            return HttpResponse(
                render_to_string(
                    "netbox_cisco_ise/endpoint_tab_content.html",
                    {
                        "object": endpoint,
                        "ise_data": ise_data,
                        "session_data": session_data,
                        "error": error,
                        "ise_url": ise_url,
                    },
                    request=request,
                )
            )
