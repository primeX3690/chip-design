# Cryo-CMOS pulse constraints, time unit ns
set evohdl_pulse_ports {pulse_direct pulse_readout}
set evohdl_shield_nets {pulse_direct pulse_readout arm start_a start_b}
set evohdl_shield_reference VSS
set_dont_touch [get_cells {U1 __evo_pwr_0}]
set_max_delay 0.193340837 -rise -to [get_ports $evohdl_pulse_ports]
set_min_delay 0.168340837 -rise -to [get_ports $evohdl_pulse_ports]
set_max_delay 0.180787323 -fall -to [get_ports $evohdl_pulse_ports]
set_min_delay 0.155787323 -fall -to [get_ports $evohdl_pulse_ports]
