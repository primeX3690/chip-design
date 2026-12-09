module ds1n51 (input wire [7:0] x, output wire [3:0] c);
    assign c = x[0] + x[1] + x[2] + x[3] + x[4] + x[5] + x[6] + x[7];
endmodule
