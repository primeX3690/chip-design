read_liberty /mnt/c/Users/ACER/OneDrive/Desktop/chip/libs/sky130_fd_sc_hd__tt_025C_1v80.lib
read_verilog output.v
link_design picorv32
set_cmd_units -time ns -capacitance pF
create_clock -name bench -period 50.0 [get_ports clk]
set ref [get_clocks bench]
set inputs {}
foreach p [all_inputs] {if {[lsearch -exact [get_ports clk] $p] < 0} {lappend inputs $p}}
set_input_delay -clock $ref 0 $inputs
set_input_transition 0.05 $inputs
set_output_delay -clock $ref 0 [all_outputs]
set_load 0.01 [all_outputs]
set_power_activity -input -activity 0.1 -duty 0.5
report_worst_slack -max -digits 9
report_power -digits 9
exit
