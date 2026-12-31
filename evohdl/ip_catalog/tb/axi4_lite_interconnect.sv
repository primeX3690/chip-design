module tb;
    localparam M=@MASTERS@, S=@SLAVES@, A=@ADDR_WIDTH@, D=@DATA_WIDTH@, B=D/8;
    localparam [A-1:0] ADDR=(S-1)*(2**@REGION_BITS@)+1;
    reg clk=0, rst=1;
    reg [M-1:0] m_awvalid=0,m_wvalid=0,m_arvalid=0,m_bready=0,m_rready=0;
    reg [M*A-1:0] m_awaddr=0,m_araddr=0;
    reg [M*3-1:0] m_awprot=0,m_arprot=0;
    reg [M*D-1:0] m_wdata=0;
    reg [M*B-1:0] m_wstrb=0;
    wire [M-1:0] m_awready,m_wready,m_arready,m_bvalid,m_rvalid;
    wire [M*2-1:0] m_bresp,m_rresp;
    wire [M*D-1:0] m_rdata;
    wire [S-1:0] s_awvalid,s_wvalid,s_arvalid,s_bready,s_rready;
    wire [S*A-1:0] s_awaddr,s_araddr;
    wire [S*3-1:0] s_awprot,s_arprot;
    wire [S*D-1:0] s_wdata;
    wire [S*B-1:0] s_wstrb;
    reg [S-1:0] s_awready=0,s_wready=0,s_arready=0,s_bvalid=0,s_rvalid=0;
    reg [S*2-1:0] s_bresp=0,s_rresp=0;
    reg [S*D-1:0] s_rdata=0;
    axi4_lite_interconnect dut(.*);
    always #5 clk=!clk;
    initial begin
        repeat (2) @(negedge clk); rst=0;
        m_wdata[(M-1)*D+:D]=32'hca5e77; m_wstrb[(M-1)*B+:B]='1; m_wvalid[M-1]=1;
        do @(posedge clk); while (!m_wready[M-1]);
        @(negedge clk); m_wvalid=0;
        repeat (2) @(negedge clk);
        m_awaddr[(M-1)*A+:A]=ADDR; m_awprot[(M-1)*3+:3]=3'b101; m_awvalid[M-1]=1;
        do @(posedge clk); while (!m_awready[M-1]);
        @(negedge clk); m_awvalid=0;
        wait (s_awvalid[S-1] && s_wvalid[S-1]); @(negedge clk);
        if (s_awaddr[(S-1)*A+:A]!=ADDR || s_awprot[(S-1)*3+:3]!=5 || s_wdata[(S-1)*D+:D]!=32'hca5e77 ||
            s_wstrb[(S-1)*B+:B]!={B{1'b1}} || $countones(s_awvalid)!=1) $fatal(1,"route payload");
        s_awready[S-1]=1; @(negedge clk);
        if (s_awvalid[S-1] || !s_wvalid[S-1]) $fatal(1,"separate AW/W");
        s_wready[S-1]=1; @(negedge clk);
        s_bvalid[S-1]=1; s_bresp[(S-1)*2+:2]=2'b10;
        @(negedge clk);
        if (!m_bvalid[M-1] || m_bresp[(M-1)*2+:2]!=2 || s_bready[S-1]) $fatal(1,"write response");
        m_bready[M-1]=1; @(negedge clk); s_bvalid=0; m_bready=0;
        m_araddr[(M-1)*A+:A]=ADDR; m_arvalid[M-1]=1;
        do @(posedge clk); while (!m_arready[M-1]);
        @(negedge clk); m_arvalid=0;
        wait (s_arvalid[S-1]); @(negedge clk); s_arready[S-1]=1;
        @(negedge clk); s_rvalid[S-1]=1; s_rdata[(S-1)*D+:D]=32'h654321;
        @(negedge clk);
        if (!m_rvalid[M-1] || m_rdata[(M-1)*D+:D]!=32'h654321 || s_rready[S-1]) $fatal(1,"read response");
        m_rready[M-1]=1; @(negedge clk); m_rready=0; s_rvalid=0;
        if (S < (2**(A-@REGION_BITS@))) begin
            m_araddr[0+:A]=S*(2**@REGION_BITS@); m_arvalid[0]=1;
            do @(posedge clk); while (!m_arready[0]);
            @(negedge clk); m_arvalid=0;
            wait (m_rvalid[0]);
            if (m_rresp[1:0]!=3 || s_arvalid) $fatal(1,"decode error");
        end
        $display("IP_TEST_PASS"); $finish;
    end
    initial begin #5000; $fatal(1,"AXI timeout"); end
endmodule
