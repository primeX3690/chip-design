module m (a, b, y);
  input a;
  input b;
  output y;
  wire _n1;
  sky130_fd_sc_hd__xor2_1 U1 (.A(a), .B(b), .X(_n1));
  assign y = _n1;
endmodule
