module ds1n9 (input wire [15:0] x, output wire p, output wire a);
    assign p = ^x;
    assign a = &x;
endmodule
