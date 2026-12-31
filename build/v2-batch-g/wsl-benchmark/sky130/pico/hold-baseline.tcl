read_liberty ../corner.lib
read_verilog evohdl.v
link_design picorv32
set_cmd_units -time ns -capacitance pF
create_clock -name bench -period 50 [get_ports clk]
set data_inputs {}
foreach port [all_inputs] {
    if {[get_full_name $port] != "clk"} {lappend data_inputs $port}
}
set_input_delay -clock bench 0 $data_inputs
set_input_transition 0.05 $data_inputs
set_output_delay -clock bench 0 [all_outputs]
set_load 0.01 [all_outputs]
report_worst_slack -max -digits 6
report_worst_slack -min -digits 6
exit
