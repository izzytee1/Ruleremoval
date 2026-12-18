from forge_backend.services.scanner_commit import display_money, round_up_revenue, statement_amount


def test_statement_financials_preserve_actual_values():
    assert statement_amount(87000) == 87000
    assert statement_amount(87001) == 87001
    assert statement_amount(87500.25) == 87500.25
    assert statement_amount(101100.12) == 101100.12
    assert statement_amount(0) == 0
    assert statement_amount(10000.01) == 10000.01


def test_negative_statement_financials_keep_sign():
    assert statement_amount(-87500.25) == -87500.25
    assert statement_amount(-87000) == -87000


def test_revenue_ceil_matches_scanner_display_rule():
    assert round_up_revenue(38191) == 50000
    assert round_up_revenue(99698) == 100000
    assert round_up_revenue(100000) == 100000
    assert round_up_revenue(162100) == 200000
    assert round_up_revenue(648600) == 650000
    assert round_up_revenue(685665) == 700000
    assert round_up_revenue(1680329) == 1700000
    assert round_up_revenue(1700000) == 1700000


def test_invalid_money_values_stay_blank():
    assert statement_amount(None) is None
    assert statement_amount("") is None
    assert statement_amount("not money") is None
    assert statement_amount(float("inf")) is None
    assert statement_amount(float("nan")) is None
    assert statement_amount(True) is None
    assert round_up_revenue(None) is None
    assert round_up_revenue("") is None
    assert round_up_revenue("not money") is None


def test_display_money():
    assert display_money(200000) == "$200,000"


def test_cross_scan_comparison_does_not_merge_obligations():
    from forge_backend.services.scanner_commit import compare_mca_scan
    old = [{'company':'Example','catalogId':'example','period':'2026-01','product':'MCA','observedTotal':1000}]
    new = [{'company':'Example','catalogId':'example','period':'2026-02','product':'MCA','observedTotal':1200,'monthlyTotal':None}]
    opts = dict(same_account=True, previous_period='2026-01', current_period='2026-02')
    result = compare_mca_scan(old,new,**opts)
    assert result[0]['priorScanComparison'] == {'priorPeriod':'2026-01','currentPeriod':'2026-02','priorObserved':1000,'currentObserved':1200}
    assert result[0]['observedTotal'] == 1200 and result[0]['monthlyTotal'] is None
    assert 'priorScanComparison' not in new[0]
    assert compare_mca_scan(old,new,**dict(opts,same_account=False)) == new
    assert compare_mca_scan(old,new,**dict(opts,current_period='2026-03')) == new
    assert compare_mca_scan(old+old,new,**opts) == new
    assert compare_mca_scan(old,new+new,**opts) == new+new
    assert compare_mca_scan(old,[],**opts) == []
