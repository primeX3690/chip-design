module pulse_decode(input start_a, start_b, arm, input [7:0] a, b,
    output pulse_direct, pulse_readout, output [7:0] command, output valid);
  assign pulse_direct = start_a;
  assign pulse_readout = start_b & arm;
  assign command = (a + b) ^ {b[3:0], a[7:4]};
  assign valid = arm & ((command[3:0] == 4'b0101) | (command[7:4] == 4'b1010));
endmodule
