"""
Unified Assessment System
Single source of truth for severity levels, health assessments, and recommendations.
All surfaces (GUI, logs, reports) derive from these functions.
"""
import re

# ============================================================================
# SEVERITY LEVELS - Universal across all diagnostics
# ============================================================================

SEVERITY_OK = "OK"
SEVERITY_NOTICE = "NOTICE"
SEVERITY_WARN = "WARN"
SEVERITY_CAUTION = "CAUTION"
SEVERITY_CRITICAL = "CRITICAL"


# ============================================================================
# BATTERY HEALTH ASSESSMENT
# ============================================================================

def assess_battery_health(health_percent, cycle_count=None):
    """
    Unified battery health assessment.
    
    Args:
        health_percent: Battery health percentage (0-100)
        cycle_count: Optional battery cycle count
        
    Returns:
        dict with keys: severity, label, description, recommendation
    """
    if health_percent >= 90:
        return {
            'severity': SEVERITY_OK,
            'label': 'Excellent',
            'description': 'Battery in excellent condition',
            'recommendation': 'No action needed',
            'color_category': 'success'
        }
    elif health_percent >= 80:
        return {
            'severity': SEVERITY_OK,
            'label': 'Good',
            'description': 'Battery in good condition',
            'recommendation': 'Normal use, no concerns',
            'color_category': 'success'
        }
    elif health_percent >= 70:
        return {
            'severity': SEVERITY_NOTICE,
            'label': 'Fair',
            'description': 'Moderate wear detected',
            'recommendation': 'Monitor over next 6-12 months',
            'color_category': 'warning'
        }
    elif health_percent >= 50:
        return {
            'severity': SEVERITY_WARN,
            'label': 'Degraded',
            'description': 'Significant wear, reduced capacity',
            'recommendation': 'Plan replacement within 3-6 months',
            'color_category': 'warning'
        }
    else:
        return {
            'severity': SEVERITY_CRITICAL,
            'label': 'Poor',
            'description': 'Critically degraded battery',
            'recommendation': 'Replacement recommended immediately',
            'color_category': 'error'
        }


# ============================================================================
# SMART / STORAGE HEALTH ASSESSMENT
# ============================================================================

def assess_smart_status(smart_data, drive_model='Unknown Drive'):
    """Keep drive-reported errors separate from endurance consumption."""
    data = smart_data or {}
    status = data.get('status', 'Unknown')

    def result(severity, label, description, recommendation, issues=None):
        color = {SEVERITY_OK: 'success', SEVERITY_NOTICE: 'info',
                 SEVERITY_WARN: 'warning', SEVERITY_CRITICAL: 'error'}[severity]
        return dict(severity=severity, label=label, description=description,
                    recommendation=recommendation, issues=issues or [], color_category=color)

    if status == 'N/A':
        return result(SEVERITY_OK, 'N/A', 'SMART not applicable (USB device)',
                      'SMART data not reliable for USB devices')

    issues = []
    output = data.get('full_smart_output', '') or ''
    # Older collectors synthesized Bad/Caution from a wear score. Explicit
    # SMART output wins over that legacy label; attribute errors still win below.
    if 'self-assessment test result: PASSED' in output:
        status = 'Good'
    if status in ('Bad', 'Failed') or 'self-assessment test result: FAILED' in output:
        issues.append('Drive reported SMART failure')
    critical = data.get('critical_warning')
    try:
        critical = int(critical, 16) if isinstance(critical, str) else int(critical or 0)
    except (ValueError, TypeError):
        critical = 0
    if critical:
        issues.append(f'NVMe critical warning: 0x{critical:02X}')
    for field, label in [('media_errors', 'media/data-integrity errors'),
                         ('pending_sectors', 'pending sectors'),
                         ('uncorrectable_errors', 'uncorrectable errors')]:
        if (data.get(field) or 0) > 0:
            issues.append(f'{data[field]} {label}')
    temp = data.get('temperature')
    def temperature_threshold(kind):
        match = re.search(rf'{kind}\s+Comp\.\s+Temp\.\s+Threshold:\s*(\d+)\s+Celsius', output)
        value = int(match.group(1)) if match else None
        return value if value is not None and 0 < value < 200 else None

    warning_temp = temperature_threshold('Warning')
    critical_temp = temperature_threshold('Critical')
    if temp is not None and critical_temp is not None and temp >= critical_temp:
        issues.append(f'Temperature {temp}°C reached drive critical threshold {critical_temp}°C')
    if issues:
        return result(SEVERITY_CRITICAL, 'SMART alert', '; '.join(issues),
                      'Back up data and investigate the reported SMART errors; replacement may be needed.',
                      issues)

    for field, label in [('reallocated_sectors', 'reallocated sectors')]:
        if (data.get(field) or 0) > 0:
            issues.append(f'{data[field]} {label}')
    if status == 'Caution':
        issues.append('Drive reports a caution status')
    if temp is not None:
        if warning_temp is not None and temp >= warning_temp:
            issues.append(f'Temperature {temp}°C reached drive warning threshold {warning_temp}°C')
        elif warning_temp is None and temp > 55:
            issues.append(f'Elevated temperature: {temp}°C (generic 55°C guideline; drive warning threshold unavailable)')

    used = data.get('percentage_used')
    source = data.get('data_source', '')
    if source == 'ESTIMATED' and not issues:
        return result(SEVERITY_NOTICE, 'SMART unavailable',
                      'Only estimated health data is available',
                      'Obtain actual SMART data before assessing drive condition.')
    passed_label = 'Windows health normal' if 'WINDOWS_HEALTH' in source else 'SMART passed'
    if used is not None:
        description = f'{used:g}% endurance used (manufacturer estimate)'
        if used >= 100:
            issues.append('Rated endurance estimate reached or exceeded')
        if issues:
            return result(SEVERITY_WARN, 'Review needed', '; '.join(issues) + '; ' + description,
                          'Review SMART details, maintain backups and plan service based on the reported warnings.',
                          issues)
        if status == 'Good':
            return result(SEVERITY_OK, passed_label, description,
                          'Maintain backups; endurance used alone does not predict a failure date.')
        return result(SEVERITY_NOTICE, 'SMART status unavailable', description,
                      'Wear data is available, but verify the overall SMART status.')

    if issues:
        return result(SEVERITY_WARN, 'Review needed', '; '.join(issues),
                      'Review SMART details and maintain backups.', issues)
    if status != 'Good':
        return result(SEVERITY_NOTICE, 'SMART unavailable',
                      'Overall SMART status could not be verified',
                      'Verify drive health manually if concerned')

    health = data.get('health_percent')
    if health is not None and health < 85:
        return result(SEVERITY_NOTICE, 'Wear reported',
                      f'Drive-reported remaining-life/health indicator: {health:g}%',
                      'Monitor the vendor-specific indicator and maintain backups; it does not predict a failure date.')
    description = ('Windows reports normal health; direct SMART unavailable'
                   if 'WINDOWS_HEALTH' in source else 'Drive reports a passing SMART status')
    return result(SEVERITY_OK, passed_label, description,
                  'Maintain normal backups and monitor SMART changes.')

# ============================================================================
# DRIVER STATUS ASSESSMENT
# ============================================================================

def assess_driver_status(driver_date_str=None, has_device_errors=False, driver_version=None, is_oem=False):
    """
    Unified driver status assessment - workstation-aware.
    
    Recognizes that OEM/workstation drivers (Quadro, Precision, ZBook, ThinkPad P)
    prioritize stability over recency. Old ≠ bad for certified workstation drivers.
    
    Args:
        driver_date_str: Driver date string (e.g. "07/05/2020")
        has_device_errors: Whether Device Manager shows errors (Boolean from WMI ConfigManagerErrorCode)
        driver_version: Driver version string (optional, for display)
        is_oem: Whether driver is OEM-signed (Acer, Dell, HP, Lenovo variants)
        
    Returns:
        dict with keys: severity, label, description, age_note
    """
    # Priority 1: Device Manager errors - always critical
    if has_device_errors:
        return {
            'severity': SEVERITY_CRITICAL,
            'label': 'Device Errors',
            'description': 'Device Manager reports errors - driver malfunction',
            'age_note': None,
            'color_category': 'error'
        }
    
    # Priority 2: No errors = working driver
    # Parse age for informational display only (not a verdict)
    age_note = None
    age_years = None
    
    if driver_date_str:
        try:
            from datetime import datetime
            driver_date = datetime.strptime(driver_date_str, "%m/%d/%Y")
            age_years = (datetime.now() - driver_date).days / 365.25
            
            # Format age note (neutral, informational)
            if age_years >= 1:
                age_note = f"Released {driver_date_str} (~{int(age_years)} year{'s' if age_years >= 2 else ''} ago)"
            else:
                age_note = f"Released {driver_date_str} (recent)"
        except:
            pass
    
    # Determine label based on driver provenance
    if is_oem:
        # OEM-certified drivers: stability prioritized, age irrelevant
        return {
            'severity': SEVERITY_OK,
            'label': 'Installed - OEM Certified',
            'description': 'OEM-signed driver, stable, no device errors',
            'age_note': age_note,
            'color_category': 'success'
        }
    else:
        # Standard assessment: working = good, age is context only
        return {
            'severity': SEVERITY_OK,
            'label': 'Installed - Working',
            'description': 'Driver stable, no device errors detected',
            'age_note': age_note,
            'color_category': 'success'
        }


# ============================================================================
# SYSTEM UPTIME ASSESSMENT
# ============================================================================

def assess_uptime(uptime_days):
    """
    Assess system uptime health.
    
    Args:
        uptime_days: System uptime in days
        
    Returns:
        dict with keys: severity, label, description, recommendation
    """
    if uptime_days < 7:
        return {
            'severity': SEVERITY_OK,
            'label': 'Normal',
            'description': f'{uptime_days} days uptime',
            'recommendation': None
        }
    elif uptime_days < 30:
        return {
            'severity': SEVERITY_NOTICE,
            'label': 'Long',
            'description': f'{uptime_days} days uptime',
            'recommendation': 'Consider restart for Windows updates'
        }
    else:
        return {
            'severity': SEVERITY_WARN,
            'label': 'Extended',
            'description': f'{uptime_days} days uptime',
            'recommendation': 'Restart recommended for updates and stability'
        }


# ============================================================================
# MEMORY USAGE ASSESSMENT
# ============================================================================

def assess_memory_usage(percent_used):
    """
    Assess memory usage level.
    
    Args:
        percent_used: Memory usage percentage
        
    Returns:
        dict with keys: severity, label, color_category
    """
    if percent_used < 60:
        return {
            'severity': SEVERITY_OK,
            'label': 'Normal',
            'color_category': 'success'
        }
    elif percent_used < 80:
        return {
            'severity': SEVERITY_NOTICE,
            'label': 'Moderate',
            'color_category': 'warning'
        }
    elif percent_used < 95:
        return {
            'severity': SEVERITY_WARN,
            'label': 'High',
            'color_category': 'warning'
        }
    else:
        return {
            'severity': SEVERITY_CRITICAL,
            'label': 'Critical',
            'color_category': 'error'
        }
