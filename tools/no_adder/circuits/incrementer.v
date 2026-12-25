// Registered unary-prefix incrementer (DR-0001): must pass.
module incrementer (input wire clk, input wire rst_n,
                    output reg [7:0] q, output wire carry);
    wire [7:0] toggle = {&q[6:0], &q[5:0], &q[4:0], &q[3:0],
                         &q[2:0], &q[1:0], q[0], 1'b1};
    always @(posedge clk or negedge rst_n)
        if (!rst_n) q <= 8'h00;
        else        q <= q ^ toggle;
    assign carry = &q;
endmodule
