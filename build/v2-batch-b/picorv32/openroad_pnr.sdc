create_clock -name core_clk -period 50 [get_ports {clk}]
set_case_analysis 0 [get_ports {scan_enable}]
