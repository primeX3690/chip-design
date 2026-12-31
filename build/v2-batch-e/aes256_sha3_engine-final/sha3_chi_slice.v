module sha3_chi_slice(input wire [4:0] a, output wire [4:0] b);
    assign b[0]=a[0]^(~a[1]&a[2]);
    assign b[1]=a[1]^(~a[2]&a[3]);
    assign b[2]=a[2]^(~a[3]&a[4]);
    assign b[3]=a[3]^(~a[4]&a[0]);
    assign b[4]=a[4]^(~a[0]&a[1]);
endmodule
