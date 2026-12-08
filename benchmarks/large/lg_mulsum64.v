module lg_mulsum64(input [63:0] a, input [63:0] b, input [63:0] c, input [63:0] d, output [128:0] p);
  assign p = a * b + c * d;
endmodule
