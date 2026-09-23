import pytest
from assessments import assess_smart_status
from report_formatter import ReportFormatter


def drive(temp=57, **extra):
    return dict(model='Test NVMe', status='Good', percentage_used=16,
                temperature=temp, full_smart_output=(
                    'Warning  Comp. Temp. Threshold:     82 Celsius\n'
                    'Critical Comp. Temp. Threshold:     85 Celsius\n'
                    'SMART overall-health self-assessment test result: PASSED'), **extra)


@pytest.mark.parametrize('temp,severity', [(57,'OK'), (81,'OK'), (82,'WARN'), (85,'CRITICAL')])
def test_drive_reported_temperature_boundaries(temp, severity):
    assert assess_smart_status(drive(temp))['severity'] == severity


def test_temperature_warning_has_reason_and_is_not_critical():
    specs = {'StorageHealth': [drive(82)]}
    formatter = ReportFormatter()
    assert not formatter._get_critical_issues_list(specs)
    html = formatter.format_diagnostic_note(specs)
    assert '<strong>Critical Issues</strong>' not in html
    assert 'Storage Warnings' in html
    assert '82°C' in html
    assert '82°C' in assess_smart_status(drive(82))['description']


def test_actual_failure_is_critical_and_explained():
    specs = {'StorageHealth': [drive(media_errors=3)]}
    formatter = ReportFormatter()
    assert '3 media/data-integrity errors' in formatter._get_critical_issues_list(specs)[0]
    assert '3 media/data-integrity errors' in ' '.join(formatter._format_critical_issues(specs))


def test_missing_threshold_keeps_explicit_generic_temperature_warning():
    result = assess_smart_status(dict(status='Good', temperature=57, percentage_used=16))
    assert result['severity'] == 'WARN'
    assert '57°C' in result['description']
    assert 'threshold unavailable' in result['description']
